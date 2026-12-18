"""The story facts the recent story-side passes record, on the web's screens.

Appearance variants and their notes (PRD 8.3), cast demotions (PRD 6.8 gate
10), ledger compaction (PRD 6.6), the reconciliation audit of parallel arcs
(PRD 6.9) and every `regen-chapter` (PRD 11.2) — each translated into
sentences by `mnp_web.reports`, never recomputed.

As in `test_web_reports.py`, each record is built by the story side's own
code or model — `appearance.variant_notes`, `CastDemotion`, `PlacedFinding`,
`Regeneration`, a real bundle's `quality_report.json` — so a reworded note or
a renamed field fails here rather than quietly degrading the page to raw text.
The web module itself never imports the story side; its tests may.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.conftest import APPEARANCE
from tests.test_web_edit import BASE, saga, stamp_bundle, words
from tests.test_web_edit_structure import SCARRED, looks_script
from tests.test_web_runs import POLL
from tests.test_web_screens import _snapshot

from mnp_core.models.script import Script
from mnp_story.appearance import variant_notes
from mnp_story.gates import _DRAWN_AS
from mnp_story.models import CastDemotion
from mnp_story.reconcile import PlacedFinding
from mnp_story.state import Regeneration
from mnp_web import reports
from mnp_web.app import create_app
from mnp_web.settings import load_settings

NAMES = {"noh_kiyan": "Noh Kiyan", "seo_danbi": "Seo Danbi"}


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
def client(stories, tmp_path, stub_program) -> TestClient:
    app = create_app(
        load_settings(stories_root=stories, workspace=(tmp_path / "ws").resolve()),
        program=stub_program,
        poll_s=POLL,
    )
    return TestClient(app, base_url=BASE)


# -- validate's look notes -----------------------------------------------------------


def noted(**changes) -> list[str]:
    """The real `variant_notes` of `looks_script` with `changes` applied."""
    data = looks_script().model_dump(mode="json")
    for scene_id, variants in changes.items():
        for chapter in data["chapters"]:
            for scene in chapter["scenes"]:
                if scene["scene_id"] == scene_id.removeprefix("s"):
                    scene["character_variants"] = variants
    return variant_notes(Script.model_validate(data))


class TestLookNotes:
    def test_a_scene_drawn_in_a_replaced_look(self) -> None:
        [raw] = noted(s0020={"noh_kiyan": "v1"})
        note = reports.look_note(raw, NAMES)
        assert note.translated, raw
        assert (note.scene, note.chapter, note.character) == ("0020", "ch_04", "noh_kiyan")
        assert note.text == (
            "Scene 0020 (ch_04) draws Noh Kiyan as v1, though v2 has applied since ch_03: "
            "right for a flashback, a slip otherwise."
        )

    def test_a_scene_that_names_no_look(self) -> None:
        [raw] = noted(s0015={})
        note = reports.look_note(raw, NAMES)
        assert note.translated, raw
        assert note.scene == "0015"
        assert (
            "Scene 0015 shows Noh Kiyan, who has 2 looks, and names none of them" in note.text
        )
        assert "Choose one on the scene's cast" in note.text

    def test_a_first_look_that_no_longer_matches(self) -> None:
        data = looks_script().model_dump(mode="json")
        data["characters"][0]["appearance"] = SCARRED
        [raw] = variant_notes(Script.model_validate(data))
        note = reports.look_note(raw, NAMES)
        assert note.translated, raw
        assert note.scene is None and note.character == "noh_kiyan"
        assert note.text.startswith("Noh Kiyan's first look (v1) no longer matches")

    def test_a_note_this_module_does_not_know_is_kept_verbatim(self) -> None:
        note = reports.look_note("scene 0042: something new the engine says")
        assert not note.translated and note.scene == "0042"
        assert note.text == "scene 0042: something new the engine says"

    def test_an_unknown_character_keeps_its_id(self) -> None:
        [raw] = noted(s0020={"noh_kiyan": "v1"})
        assert "draws noh_kiyan as v1" in reports.look_note(raw).text


# -- the run's record ----------------------------------------------------------------


def demotion(**kw) -> dict:
    fields = dict(
        character_id="varo_kest",
        name="Varo Kest",
        from_tier="principal",
        to_tier="recurring",
        scenes=2,
        cap=2,
    )
    fields.update(kw)
    return CastDemotion(**fields).model_dump(mode="json")


def finding(chapter: str, claim: str) -> dict:
    return PlacedFinding(
        arc_id="arc_2",
        chapter_id=chapter,
        severity="major",
        scene_id="0014",
        claim=claim,
        conflicts_with="the ferryman drowned in arc 1",
        suggested_fix="Give the line to his daughter",
    ).model_dump(mode="json")


AT = datetime(2026, 9, 27, 12, 3, tzinfo=timezone.utc)


def regen(chapter: str, *, kept: bool, reason: str = "", notes: str = "") -> dict:
    return Regeneration(
        chapter_id=chapter, at=AT, kept=kept, reason=reason, spent_usd=1.97, notes=notes
    ).model_dump(mode="json")


def chosen_looks(*, later: bool = False) -> list[dict]:
    """`quality_report.json`'s `looks`, as the story side writes it for a
    bundle whose protagonist changed more often than a bundle carries: part
    one of a story (`later` False), or a later part that carries only the
    looks in force during it."""
    from tests.test_bible import bible_payload
    from tests.test_look_selection import chapters_from, look, record_of

    from mnp_story.appearance import looks_report
    from mnp_story.models import StoryBible

    bible_ = StoryBible.model_validate(bible_payload()).finalise()
    if later:
        chapters = chapters_from(3, 21, [10, 10])
        looks = [
            look("v2", "ch_01", "0003"),
            look("v3", "ch_02", "0014"),
            look("v4", "ch_03", "0025"),
            look("v5", "ch_04", "0035"),
        ]
    else:
        chapters = chapters_from(1, 1, [10, 10])
        looks = [
            look(f"v{n}", "ch_01" if n < 5 else "ch_02", f"{(n - 1) * 3:04d}")
            for n in range(2, 8)
        ]
    return looks_report(chapters, bible_, record_of("Noh Kiyan", *looks))


class TestTheRunsRecord:
    def test_the_production_words_are_the_story_sides(self) -> None:
        """What a demotion changes in production, said as the run's own
        warning says it (`gates._DRAWN_AS`)."""
        for tier, words_ in _DRAWN_AS.items():
            assert reports.TIER_DRAWN[tier] == words_, tier

    def test_a_demotion_in_a_sentence(self) -> None:
        [found] = reports.demotions({"cast_demotions": [demotion()]})
        assert found.sentence == (
            "Varo Kest was moved from principal to recurring: the principal tier was over "
            "its cap of 2, and Varo Kest is in 2 scenes, among the fewest of that tier. "
            "Production draws a recurring character from one bust reference sheet, with no "
            "full-body sheet."
        )
        [minor] = reports.demotions({"cast_demotions": [demotion(to_tier="minor", scenes=1)]})
        assert "is in 1 scene," in minor.sentence
        assert "with no reference sheet at all" in minor.sentence

    def test_a_report_that_predates_a_record_says_nothing_of_it(self) -> None:
        assert reports.demotions({}) is None
        assert reports.compaction({}) is None
        assert reports.reconciliation({}) is None
        assert reports.regenerations({}) is None
        assert reports.looks_carried({}) is None

    def test_compactions(self) -> None:
        assert "never compacted" in reports.compaction({"compactions": 0})
        text = reports.compaction({"compactions": 3})
        assert "compacted 3 times" in text
        assert "continuity.json keeps every fact as written" in text
        assert reports.compaction({"compactions": "x"}) is None

    def test_a_sequential_story_had_nothing_to_reconcile(self) -> None:
        found = reports.reconciliation({"reconciliation": None})
        assert found is not None and not found.ran
        assert "Written one chapter at a time" in found.sentence

    def test_a_parallel_storys_reconciliation(self) -> None:
        record = {
            "reconciliation": {
                "arcs": ["arc_2", "arc_3"],
                "not_reconciled": [{"arc_id": "arc_4", "reason": "the ceiling was reached"}],
                "rewritten": ["ch_05"],
                "unresolved": [
                    finding("ch_03", "The ferryman rows the courier across"),
                    finding("ch_07", "A claim on another part's chapter"),
                ],
            }
        }
        found = reports.reconciliation(record, ["ch_01", "ch_02", "ch_03", "ch_04"])
        assert found.ran and found.arcs == ["arc_2", "arc_3"]
        assert found.not_reconciled == [("arc_4", "the ceiling was reached")]
        assert "checked against the arcs before them: arc_2, arc_3" in found.sentence
        assert "ch_05 was rewritten for a contradiction with an earlier arc" in found.sentence
        assert [c.claim for c in found.unresolved] == ["The ferryman rows the courier across"]
        assert [c.chapter for c in found.unresolved_elsewhere] == ["ch_07"]

    def test_regenerations_kept_and_discarded(self) -> None:
        here, elsewhere = reports.regenerations(
            {
                "regenerated": [
                    regen("ch_02", kept=True, notes="Make the duel cost more"),
                    regen("ch_03", kept=False, reason="it adds 2 unresolved contradictions"),
                    regen("ch_07", kept=True),
                ]
            },
            ["ch_01", "ch_02", "ch_03", "ch_04"],
        )
        assert [r.chapter for r in here] == ["ch_02", "ch_03"]
        assert [r.chapter for r in elsewhere] == ["ch_07"]
        assert here[0].sentence == (
            "ch_02 was written again with mnp-story regen-chapter (2026-09-27 12:03 UTC, "
            "$1.97) and kept: the chapter as it stands is the new one."
        )
        assert here[0].notes == "Make the duel cost more"
        assert "and discarded — it adds 2 unresolved contradictions — so the draft" in (
            here[1].sentence
        )

    def test_the_looks_a_bundle_carries_in_sentences(self) -> None:
        """Built by the story side's own choice (`appearance.looks_report`)."""
        [selected] = reports.looks_carried({"looks": chosen_looks()})
        assert selected.sentence.startswith(
            f"Noh Kiyan: 7 looks are recorded by this bundle's end, more than a bundle "
            f"carries, so it carries {' '.join(selected.carried)} and not "
            f"{' '.join(selected.dropped)}."
        )
        assert (
            f"{selected.behind} of 20 scenes showing them are drawn behind the story, at most "
            "1 change behind" in selected.sentence
        )
        assert "never one that has not happened yet" in selected.sentence
        [span] = reports.looks_carried({"looks": chosen_looks(later=True)})
        assert span.rule == "span" and span.carried == ["v3", "v4", "v5"]
        assert "no scene is drawn behind the story" in span.sentence
        assert reports.looks_carried({"looks": []}) == []

    def test_a_real_run_writes_every_record_this_reads(self, tmp_path) -> None:
        from tests.conftest import write_story_bundle

        path = write_story_bundle(tmp_path / "real")
        quality = json.loads((path / "quality_report.json").read_text(encoding="utf-8"))
        assert reports.demotions(quality) == []
        assert "never compacted" in reports.compaction(quality)
        assert not reports.reconciliation(quality).ran
        assert reports.regenerations(quality) == ([], [])
        assert reports.looks_carried(quality) == []


# -- on the Story screen -------------------------------------------------------------


def with_reports(path: Path, *, quality: dict, validation: dict | None = None) -> Path:
    """`quality` merged into a run's report of the bundle's own stamp time;
    `validation` written as the report behind its stamp."""
    manifest = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
    base = {"verdict": manifest["gates"]["quality"], "gates": [], "warnings": []}
    (path / "quality_report.json").write_text(json.dumps({**base, **quality}), "utf-8")
    if validation is not None:
        stamped = manifest["validated_at"]
        report = {"validated_at": stamped, "validator": "mnp-story test", **validation}
        report.setdefault("verdict", manifest["gates"]["quality"])
        report.setdefault("gates", [])
        (path / "validation_report.json").write_text(json.dumps(report), "utf-8")
    return path


class TestTheGateReport:
    def test_every_record_of_the_run_is_said(self, stories, client) -> None:
        path = stamp_bundle(stories / "solo", looks_script())
        with_reports(
            path,
            quality={
                "cast_demotions": [demotion()],
                "compactions": 2,
                "reconciliation": {
                    "arcs": ["arc_2"],
                    "not_reconciled": [],
                    "rewritten": [],
                    "unresolved": [finding("ch_03", "The ferryman rows the courier across")],
                },
                "regenerated": [
                    regen("ch_02", kept=True, notes="Make the duel cost more"),
                    regen("ch_09", kept=False, reason="a later chapter's record breaks"),
                ],
            },
        )
        before = _snapshot(stories)
        text = words(client.get("/story/solo?section=report"))
        assert "Cast tiers" in text
        assert "Varo Kest was moved from principal to recurring" in text
        assert (
            "The continuity record outgrew its prompt budget, so it was compacted 2 times"
            in (text)
        )
        assert "Arcs written side by side" in text
        assert "checked against the arcs before them: arc_2" in text
        assert "The ferryman rows the courier across" in text
        assert "Chapters written again" in text
        assert "ch_02 was written again with mnp-story regen-chapter" in text
        assert "The notes it was given: “Make the duel cost more”" in text
        assert "On chapters not in this script (1)" in text
        assert _snapshot(stories) == before, "the page only reads"

    def test_the_looks_a_bundle_carries_are_said(self, stories, client) -> None:
        path = stamp_bundle(stories / "solo", looks_script())
        with_reports(path, quality={"looks": chosen_looks()})
        text = words(client.get("/story/solo?section=report"))
        assert "Looks carried" in text
        assert "A bundle carries at most four looks per character" in text
        assert "Noh Kiyan: 7 looks are recorded by this bundle's end" in text
        with_reports(path, quality={"looks": []})
        assert "Every character's looks fit what a bundle carries" in words(
            client.get("/story/solo?section=report")
        )

    def test_a_sequential_story_says_so_quietly_and_no_demotion_is_said_as_none(
        self, stories, client
    ) -> None:
        path = stamp_bundle(stories / "solo", looks_script())
        with_reports(
            path,
            quality={"cast_demotions": [], "compactions": 0, "reconciliation": None},
        )
        text = words(client.get("/story/solo?section=report"))
        assert "Written one chapter at a time" in text
        assert "The run moved no one down a tier." in text
        assert "never compacted" in text
        assert "Chapters written again" not in text

    def test_an_older_report_shows_none_of_it(self, stories, client) -> None:
        path = stamp_bundle(stories / "solo", looks_script())
        with_reports(path, quality={})
        text = words(client.get("/story/solo?section=report"))
        for heading in (
            "Cast tiers",
            "Arcs written side by side",
            "The continuity record",
            "Looks carried",
        ):
            assert heading not in text

    def test_the_look_notes_of_the_validation_behind_the_stamp(self, stories, client) -> None:
        path = stamp_bundle(stories / "solo", looks_script())
        [raw] = noted(s0020={"noh_kiyan": "v1"})
        with_reports(path, quality={}, validation={"variant_notes": [raw]})
        text = words(client.get("/story/solo?section=report"))
        assert "Looks to check" in text
        assert (
            "Scene 0020 (ch_04) draws Noh Kiyan as v1, though v2 has applied since ch_03"
            in (text)
        )
        with_reports(path, quality={}, validation={"variant_notes": []})
        assert "noted nothing about the scenes' looks" in words(
            client.get("/story/solo?section=report")
        )

    def test_the_edit_card_shows_a_note_and_the_page_one_on_a_characters_looks(
        self, stories, client
    ) -> None:
        path = stamp_bundle(stories / "solo", looks_script())
        data = looks_script().model_dump(mode="json")
        data["characters"][0]["appearance"] = SCARRED
        v1 = variant_notes(Script.model_validate(data))
        [scene] = noted(s0020={"noh_kiyan": "v1"})
        with_reports(path, quality={}, validation={"variant_notes": [*v1, scene]})
        response = client.get("/story/solo/edit")
        assert "Looks, at the last validation" in words(response)
        assert "Noh Kiyan's first look (v1) no longer matches" in words(response)
        card = response.text.split('id="scene-0020"', 1)[1].split("</article>", 1)[0]
        assert "At the last validation" in card
        # A report older than the stamp is not this script's.
        report = json.loads((path / "validation_report.json").read_text("utf-8"))
        report["validated_at"] = (AT - timedelta(days=30)).isoformat()
        (path / "validation_report.json").write_text(json.dumps(report), "utf-8")
        assert "At the last validation" not in client.get("/story/solo/edit").text


# -- the Cast tab --------------------------------------------------------------------


def bible(*, tier: str = "principal") -> dict:
    return {
        "characters": [
            {
                "character_id": "noh_kiyan",
                "name": "Noh Kiyan",
                "role": "protagonist",
                "tier": tier,
                "want": "to pay the debt",
                "flaw": "counts too much",
                "appearance": APPEARANCE,
                "identity_cue": "Noh Kiyan, black-haired young fighter",
            }
        ]
    }


def saga_with_looks(root: Path) -> Path:
    """A story in two parts whose second part introduces a look: v2 from
    ch_05. Every part holds the blueprint, as a run writes it."""
    story = saga(root)
    for name in ("part_01", "part_02"):
        (story / name / "story_bible.json").write_text(json.dumps(bible()), "utf-8")
    later = story / "part_02"
    data = json.loads((later / "script.json").read_text(encoding="utf-8"))
    data["characters"][0]["variants"] = [
        {"variant_id": "v1", "from_chapter": "ch_01", "appearance": APPEARANCE},
        {
            "variant_id": "v2",
            "from_chapter": "ch_05",
            "appearance": SCARRED,
            "appearance_delta": "a raw burn scar across the left jaw",
            "identity_cue": "Noh Kiyan, scarred fighter",
        },
    ]
    (later / "script.json").write_text(json.dumps(data, indent=2), "utf-8")
    return story


class TestTheCastTab:
    def test_every_look_of_the_story_from_its_last_part(self, stories, client) -> None:
        saga_with_looks(stories)
        for part in (1, 2):
            text = words(client.get(f"/story/saga?section=cast&part={part}"))
            assert "v1 from ch_01 (part 1) — the blueprint's look" in text
            assert "v2 from ch_05 (part 2) — a raw burn scar across the left jaw:" in text
            assert "Cue: Noh Kiyan, scarred fighter" in text

    def test_a_look_added_since_is_shown_without_a_restart(self, stories, client) -> None:
        story = saga_with_looks(stories)
        assert "v3 from" not in words(client.get("/story/saga?section=cast"))
        later = story / "part_02"
        data = json.loads((later / "script.json").read_text(encoding="utf-8"))
        data["characters"][0]["variants"].append(
            {
                "variant_id": "v3",
                "from_chapter": "ch_07",
                "appearance": SCARRED + " Grey streaks in the hair.",
                "appearance_delta": "grey streaks in the hair",
            }
        )
        (later / "script.json").write_text(json.dumps(data), "utf-8")
        assert "v3 from ch_07 (part 2)" in words(client.get("/story/saga?section=cast"))

    def test_a_recorded_look_no_part_draws_is_said(self, stories, client) -> None:
        """The record holds every look; a part carries at most four. One the
        record holds and no part carries is shown, and said so."""
        story = saga_with_looks(stories)
        record = {
            "appearances": {
                "Noh Kiyan": [
                    {
                        "variant_id": "v2",
                        "from_chapter": "ch_05",
                        "scene_id": "0026",
                        "appearance": SCARRED,
                        "appearance_delta": "a raw burn scar across the left jaw",
                        "identity_cue": "Noh Kiyan, scarred fighter",
                    },
                    {
                        "variant_id": "v3",
                        "from_chapter": "ch_06",
                        "scene_id": "0031",
                        "appearance": SCARRED + " One ear gone.",
                        "appearance_delta": "the left ear lost to a blade",
                    },
                ]
            }
        }
        (story / "part_02" / "continuity.json").write_text(json.dumps(record), "utf-8")
        text = words(client.get("/story/saga?section=cast"))
        assert "v2 from ch_05 (part 2) — a raw burn scar across the left jaw:" in text
        assert "Drawn in part 2." in text
        assert "v3 from ch_06 (part 2) — the left ear lost to a blade:" in text
        assert (
            "Recorded, not drawn: a bundle carries at most four looks per character, and "
            "no part carries this one." in text
        )
        assert "One look all story long" not in text

    def test_a_demoted_character_says_so_on_the_card(self, stories, client) -> None:
        story = saga_with_looks(stories)
        for name in ("part_01", "part_02"):
            (story / name / "story_bible.json").write_text(
                json.dumps(bible(tier="recurring")), "utf-8"
            )
        with_reports(
            story / "part_02",
            quality={"cast_demotions": [demotion(character_id="noh_kiyan", name="Noh Kiyan")]},
        )
        text = words(client.get("/story/saga?section=cast"))
        assert "Noh Kiyan was moved from principal to recurring" in text
        assert "Production draws a recurring character from one bust reference sheet" in text

    def test_a_cast_with_no_looks_recorded_says_what_production_draws(
        self, stories, client
    ) -> None:
        story = saga(stories)
        for name in ("part_01", "part_02"):
            (story / name / "story_bible.json").write_text(json.dumps(bible()), "utf-8")
        text = words(client.get("/story/saga?section=cast"))
        assert "No looks are recorded for this cast" in text
