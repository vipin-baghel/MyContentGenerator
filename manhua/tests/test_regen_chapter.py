"""`mnp-story regen-chapter`: one chapter written again. PRD 11.2.

A regeneration is a gate rewrite the operator asked for, so the properties
pinned here are the gate rewrite's, reached from the command line:

* **It is a chapter**, written from the record as it stood before it, with
  the operator's notes first in the prompt and the replaced draft's keeps
  after them; audited and extracted; its contribution swapped into the
  record; its scene ids kept.
* **It only touches its part.** That part's bundle is written again and
  re-stamped; every other part is left byte for byte; a later part whose
  record still cites the replaced draft is named.
* **It is discarded exactly when a gate rewrite would be**, the draft and its
  bundle left as they were, with no flag to keep it.
* **Money.** Priced as one chapter, free under `--dry-run`, asked for (and
  refused with nobody at a terminal without `--yes`), bounded by its own
  `--max-cost`, booked into the story's spend — and never into the story's
  regeneration budget.

Every provider is stubbed (`tests.test_gate_rounds.Script`).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.test_appearance_variants import change
from tests.test_gate_rounds import (
    Script,
    build,
    closes,
    distinct,
    plan,
    provider,
    states,
)
from tests.test_runner import AUDIT_BAD, AUDIT_OK
from typer.testing import CliRunner

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.logs import enable_events
from mnp_core.models.bundle import read_manifest, validation_problem
from mnp_story.bundle import gate_settings_for, write_story
from mnp_story.cli import app
from mnp_story.estimate import MEASURED_USD
from mnp_story.ledger import LEGACY_LOOK_FOLD_MARK
from mnp_story.regen import MAX_NOTES
from mnp_story.runner import RunBudget
from mnp_story.state import StoryState

cli = CliRunner()
PREMISE = "a lamplighter who can relight dead stars, one memory at a time"
NOTE = "Make the lamplighter hesitate at the gate before she lights it."


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def write(tmp_path: Path, *, arcs: int = 2, parts: int = 1, ledger=None, name="story") -> Path:
    """A story written and checkpointed as `generate` leaves one."""
    root = tmp_path / name
    tags = "abcdefgh"
    prov = provider(
        prose={f"ch_{n:02d}": [distinct(tags[n - 1])] for n in range(1, arcs + 1)},
        ledger=ledger
        or (
            {
                "ch_01": [states("The first draft's lantern is blue")],
                "ch_02": [closes("what it wants", "0024", "Chapter two's own fact")],
            }
            if parts == 1
            else {
                "ch_01": [states("The first draft's lantern is blue")],
                "ch_02": [closes("question for part 1", "0024")],
                "ch_03": [states()],
                "ch_04": [closes("question for part 2", "0048")],
            }
        ),
        arcs=arcs,
        parts=parts,
    )
    runner = build(
        prov,
        arcs=arcs,
        parts=parts,
        state_path=root / ".work" / "story_state.json",
        budget=RunBudget(max_total_regenerations=6, max_gate_rounds=0),
    )
    result = runner.run(PREMISE)
    write_story(
        root,
        result,
        plan(arcs, parts),
        premise=PREMISE,
        generator="mnp-story test",
        models=runner.models,
        costs=runner.costs,
        gate_settings=gate_settings_for(runner.gate_config, policy="regenerate"),
    )
    return root


def replacement(**kw) -> Script:
    """The provider a regeneration of ch_01 meets: one draft, one update."""
    chapter = kw.pop("chapter", "ch_01")
    return Script(
        prose={chapter: [kw.pop("prose", distinct("r"))]},
        ledger={chapter: [kw.pop("ledger", states("The regen's lantern is green"))]},
        audit=kw.pop("audit", [AUDIT_OK]),
        **kw,
    )


def regen(monkeypatch, prov, path: Path, names: str, *flags: str):
    monkeypatch.setattr("mnp_story.cli.get_provider", lambda name, **kw: prov)
    return cli.invoke(app, ["regen-chapter", str(path), "--protected-names", names, *flags])


def state_of(root: Path) -> StoryState:
    return StoryState.model_validate_json(
        (root / ".work" / "story_state.json").read_text(encoding="utf-8")
    )


def script_of(folder: Path) -> dict:
    return json.loads((folder / "script.json").read_text(encoding="utf-8"))


def tree(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def events(result) -> list[dict]:
    return [json.loads(line) for line in result.stderr.splitlines() if line.strip()]


def opens(chapter: dict) -> str:
    return chapter["scenes"][0]["narration"].split()[0]


class TestItRewritesOnlyThatChapter:
    def test_the_chapter_is_replaced_and_its_part_restamped(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path)
        before = script_of(root)
        stamped = read_manifest(root).validated_at
        result = regen(monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--yes")
        assert result.exit_code == 0, result.output
        after = script_of(root)
        assert opens(after["chapters"][0]) == "r"
        assert after["chapters"][1] == before["chapters"][1], "ch_02 untouched"
        manifest = read_manifest(root)
        assert manifest.validated_at > stamped
        assert validation_problem(root, manifest) is None, "re-stamped, current"
        assert "r0x0" in (root / "transcript.txt").read_text(encoding="utf-8")

    def test_its_contribution_replaces_the_drafts_in_the_record(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path)
        regen(monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--yes")
        state = state_of(root)
        assert opens(state.chapters[0].model_dump()) == "r"
        assert state.chapter_updates["ch_01"].established_facts == [
            "The regen's lantern is green"
        ]
        facts = [f.fact for f in state.ledger.established_facts]
        assert "The regen's lantern is green" in facts
        assert "The first draft's lantern is blue" not in facts
        assert "Chapter two's own fact" in facts, "later chapters keep theirs"
        continuity = json.loads((root / "continuity.json").read_text(encoding="utf-8"))
        assert any(
            f["fact"] == "The regen's lantern is green" for f in continuity["established_facts"]
        )

    def test_it_keeps_its_scene_ids(self, tmp_path, monkeypatch, names) -> None:
        """A longer replacement takes letter suffixes, never ch_02's first id."""
        root = write(tmp_path)
        prov = replacement(prose=distinct("r", scenes=14))
        result = regen(monkeypatch, prov, root, names, "--chapter", "ch_01", "--yes")
        assert result.exit_code == 0, result.output
        first, second = script_of(root)["chapters"]
        assert [s["scene_id"] for s in first["scenes"]][-3:] == ["0012", "0012a", "0012b"]
        assert second["scenes"][0]["scene_id"] == "0013"

    def test_the_spend_is_the_storys_and_the_budget_is_not_touched(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path)
        was = state_of(root)
        regen(monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--yes")
        now = state_of(root)
        # Prose, audit, ledger: three stub calls at $0.01.
        assert now.costs["calls"] == was.costs["calls"] + 3
        assert now.costs["total_usd"] == pytest.approx(was.costs["total_usd"] + 0.03)
        assert now.regenerations_used == was.regenerations_used
        (record,) = now.regenerated
        assert record.chapter_id == "ch_01" and record.kept
        assert record.spent_usd == pytest.approx(0.03)
        spend = read_manifest(root).spend
        assert spend is not None and spend.calls == now.costs["calls"]
        report = json.loads((root / "quality_report.json").read_text(encoding="utf-8"))
        assert report["regenerated"][0]["chapter_id"] == "ch_01"


class TestInAStoryInParts:
    def test_only_its_part_is_written_again(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path, arcs=4, parts=2)
        other = tree(root / "part_02")
        index = json.loads((root / "story.json").read_text(encoding="utf-8"))
        result = regen(monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--yes")
        assert result.exit_code == 0, result.output
        assert tree(root / "part_02") == other, "part two is left byte for byte"
        assert opens(script_of(root / "part_01")["chapters"][0]) == "r"
        now = json.loads((root / "story.json").read_text(encoding="utf-8"))
        assert now["parts"][1] == index["parts"][1]
        assert now["spend"]["calls"] == index["spend"]["calls"] + 3

    def test_a_part_folder_is_accepted_and_the_wrong_part_refused(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path, arcs=4, parts=2)
        ok = regen(
            monkeypatch,
            replacement(),
            root / "part_01",
            names,
            "--chapter",
            "ch_01",
            "--dry-run",
            "--json",
        )
        assert ok.exit_code == 0, ok.output
        assert json.loads(ok.stdout)["chapter"]["part"] == 1
        wrong = regen(
            monkeypatch,
            replacement(),
            root / "part_02",
            names,
            "--chapter",
            "ch_01",
            "--dry-run",
            "--json",
        )
        assert wrong.exit_code == 2
        assert "is in part 1" in json.loads(wrong.stdout)["detail"]

    def test_a_later_part_its_citation_breaks_is_named(
        self, tmp_path, monkeypatch, names
    ) -> None:
        """ch_02 answers part one's question in its last scene, 0024. A
        replacement three scenes shorter answers it in 0021, and part two's
        record — written against the draft — still cites 0024."""
        root = write(tmp_path, arcs=4, parts=2)
        prov = replacement(
            chapter="ch_02",
            prose=distinct("r", scenes=9),
            ledger=closes("question for part 1", "0021"),
        )
        result = regen(
            monkeypatch, prov, root, names, "--chapter", "ch_02", "--yes", "--log-json"
        )
        assert result.exit_code == 0, result.output
        finish = next(e for e in events(result) if e.get("event") == "run.finish")
        (moved,) = finish["closures"]
        assert (moved["was"], moved["now"]) == ("0024", "0021")
        (later,) = finish["later_parts"]
        assert later["part"] == 2 and later["changed"] is True
        assert later["now"] == "fail" and "0024" in " ".join(later["findings"])


def show_checkpoint(monkeypatch, root: Path, names: str) -> dict:
    result = regen_free(monkeypatch, ["show", str(root), "--what", "checkpoint", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)["checkpoint"]


def regen_free(monkeypatch, args: list[str]):
    """A command that spends nothing, with a provider nothing may call."""
    nothing = Script(prose={}, ledger={})
    monkeypatch.setattr("mnp_story.cli.get_provider", lambda name, **kw: nothing)
    return cli.invoke(app, args)


#: A two-part story whose ch_03 records a change of look: part two carries
#: v1 and v2 (from ch_03).
LOOK_IN_PART_TWO = {
    "ch_01": [states("The first draft's lantern is blue")],
    "ch_02": [closes("question for part 1", "0024")],
    "ch_03": [states(appearance_changes=[change("0026")])],
    "ch_04": [closes("question for part 2", "0048")],
}


class TestTheOtherPartsLooksAreLeftAlone:
    """Looks take their ids from their place, and a later part's script is
    built from a record whose looks run through every earlier part. A
    replacement that added a look ahead of part two's renumbered it in the
    checkpoint while part two's bundle, which nothing rewrites, kept the old
    numbering: part two then read as hand-edited everywhere the two were
    compared, and never drew the new look."""

    def test_a_look_added_ahead_of_a_later_look_is_discarded(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path, arcs=4, parts=2, ledger=LOOK_IN_PART_TWO)
        both = tree(root)
        prov = replacement(ledger=states(appearance_changes=[change("0005", delta="a burn")]))
        result = regen(monkeypatch, prov, root, names, "--chapter", "ch_01", "--yes")
        assert result.exit_code == 5, result.output
        assert "moves Noh Kiyan's later looks" in result.output.replace("\n", " ")
        assert {k: v for k, v in tree(root).items() if not k.startswith(".work")} == {
            k: v for k, v in both.items() if not k.startswith(".work")
        }, "neither bundle touched"
        seen = show_checkpoint(monkeypatch, root, names)
        assert seen["folder"]["consistent"] is True
        later = regen(
            monkeypatch, replacement(chapter="ch_04"), root, names,
            "--chapter", "ch_04", "--dry-run", "--json",
        )  # fmt: skip
        assert later.exit_code == 0, later.output

    def test_a_look_that_would_reach_a_later_part_is_discarded(
        self, tmp_path, monkeypatch, names
    ) -> None:
        """No later look to renumber: part two would simply carry a look its
        bundle does not have."""
        root = write(tmp_path, arcs=4, parts=2)
        other = tree(root / "part_02")
        prov = replacement(ledger=states(appearance_changes=[change("0005")]))
        result = regen(monkeypatch, prov, root, names, "--chapter", "ch_01", "--yes")
        assert result.exit_code == 5, result.output
        text = " ".join(result.output.split())
        assert "changes the looks part 2 is drawn with (noh_kiyan)" in text
        assert tree(root / "part_02") == other
        assert show_checkpoint(monkeypatch, root, names)["folder"]["consistent"] is True
        (record,) = state_of(root).regenerated
        assert record.kept is False and "part 2" in record.reason

    def test_in_a_single_video_the_same_look_is_kept(
        self, tmp_path, monkeypatch, names
    ) -> None:
        """No other part to leave alone, and no later look: swapped in."""
        root = write(tmp_path)
        prov = replacement(ledger=states(appearance_changes=[change("0005")]))
        result = regen(monkeypatch, prov, root, names, "--chapter", "ch_01", "--yes")
        assert result.exit_code == 0, result.output
        noh = next(c for c in script_of(root)["characters"] if c["character_id"] == "noh_kiyan")
        assert [v["variant_id"] for v in noh["variants"]] == ["v1", "v2"]


class TestHandEditsOutsideTheChapters:
    """`rewrite_part` builds the whole script from the checkpoint — title,
    style, cast and looks — so a validated hand edit to any of them was
    silently reverted, and `show --what checkpoint` called the bundle a
    match (PRD 11.2, 4.5, 8.3)."""

    def _edit(self, root: Path) -> None:
        data = script_of(root)
        data["title"] = "A Title Edited By Hand, Not By The Run"
        noh = next(c for c in data["characters"] if c["character_id"] == "noh_kiyan")
        noh["appearance"] = "HAND-EDITED: " + noh["appearance"]
        noh["variants"][0]["appearance"] = noh["appearance"]
        (root / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        validated = regen_free(monkeypatch=self.monkeypatch, args=["validate", str(root)])
        assert validated.exit_code == 0, validated.output

    def test_they_are_refused_for_free_and_named(self, tmp_path, monkeypatch, names) -> None:
        self.monkeypatch = monkeypatch
        root = write(tmp_path)
        self._edit(root)
        edited = script_of(root)
        result = regen(
            monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--dry-run", "--json"
        )
        assert result.exit_code == 2, result.output
        detail = json.loads(result.stdout)["detail"]
        assert "outside its chapters" in detail
        assert "title" in detail and "characters: noh_kiyan (appearance, variants)" in detail
        paid = regen(monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--yes")
        assert paid.exit_code == 2
        assert script_of(root) == edited, "nothing reverted"

    def test_the_checkpoint_view_says_so(self, tmp_path, monkeypatch, names) -> None:
        self.monkeypatch = monkeypatch
        root = write(tmp_path)
        (bundle,) = show_checkpoint(monkeypatch, root, names)["folder"]["bundles"]
        assert bundle["matches_checkpoint"] is True
        self._edit(root)
        (bundle,) = show_checkpoint(monkeypatch, root, names)["folder"]["bundles"]
        assert bundle["matches_checkpoint"] is False and bundle["edited_chapters"] == []
        assert bundle["edited_fields"] == [
            "title",
            "characters: noh_kiyan (appearance, variants)",
        ]


class TestABundleFromBeforeLooks:
    """Written before looks existed, a part carries no `variants` and no
    scene a look. Writing it again brings it up to PRD 8.3 — every scene
    names its cast's look, v1 — which changes the image hash of scenes
    nothing about whose drawing changed: said before and after, and never
    mistaken for a hand edit."""

    def _pre_looks(self, root: Path, monkeypatch) -> None:
        data = script_of(root)
        for character in data["characters"]:
            character["variants"] = []
        for chapter in data["chapters"]:
            for scene in chapter["scenes"]:
                scene["character_variants"] = {}
        (root / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        assert regen_free(monkeypatch, ["validate", str(root)]).exit_code == 0

    def test_it_is_not_an_edit_and_the_rekeyed_images_are_counted(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path)
        self._pre_looks(root, monkeypatch)
        (bundle,) = show_checkpoint(monkeypatch, root, names)["folder"]["bundles"]
        assert bundle["matches_checkpoint"] is True
        dry = regen(
            monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--dry-run", "--json"
        )
        assert dry.exit_code == 0, dry.output
        assert json.loads(dry.stdout)["rekeys_images"] == 12, "every ch_02 scene shows Noh"
        human = regen(
            monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--dry-run"
        )
        text = " ".join(human.output.split())
        assert "re-keys" in text and "before looks existed" in text
        result = regen(
            monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--yes", "--log-json"
        )
        assert result.exit_code == 0, result.output
        finish = next(e for e in events(result) if e.get("event") == "run.finish")
        assert finish["rekeyed_images"] == 12

    def test_a_bundle_written_since_rekeys_nothing(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path)
        dry = regen(
            monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--dry-run", "--json"
        )
        assert json.loads(dry.stdout)["rekeys_images"] == 0


def _looks(*scenes: str) -> list[dict]:
    """One change of look for Noh Kiyan at each scene, each its own."""
    return [
        change(scene, delta=f"change at {scene}", look=f"Noh Kiyan, changed at {scene}.")
        for scene in scenes
    ]


#: Six changes for Noh Kiyan, three in each chapter: more than a bundle
#: carries, so the part's four are chosen over both chapters (PRD 8.3) —
#: v1 v3 v5 v7, and ch_01's last four scenes draw v3. With ch_02's three
#: moved to its last scenes, the part carries v1 v3 v4 v6 and they draw v4.
SIX_LOOKS = {
    "ch_01": [states(appearance_changes=_looks("0003", "0006", "0009"))],
    "ch_02": [
        closes("what it wants", "0024", appearance_changes=_looks("0013", "0014", "0016"))
    ],
}


class TestAPartWhoseLooksWereChosen:
    """A part whose character changed more often than a bundle carries has
    its looks chosen over all of its chapters (`appearance.select_looks`), so
    a regeneration — which changes where its chapter's looks begin — can
    change which looks the part carries, and what the part's *other*
    chapters draw. The pre-flight counted only a pre-looks part's migration
    and `run.finish` repeated it: both said 0 while production would redraw
    scenes nobody asked to change."""

    def _regen_last(self, tmp_path, monkeypatch, names):
        root = write(tmp_path, ledger=SIX_LOOKS)
        before = script_of(root)
        prov = replacement(
            chapter="ch_02",
            ledger=closes(
                "what it wants", "0024", appearance_changes=_looks("0022", "0023", "0024")
            ),
        )
        return root, before, prov

    def test_the_dry_run_says_the_looks_were_chosen(self, tmp_path, monkeypatch, names) -> None:
        root, _, prov = self._regen_last(tmp_path, monkeypatch, names)
        dry = regen(monkeypatch, prov, root, names, "--chapter", "ch_02", "--dry-run", "--json")
        assert dry.exit_code == 0, dry.output
        body = json.loads(dry.stdout)
        assert body["looks_selected"] == ["noh_kiyan"]
        human = regen(monkeypatch, prov, root, names, "--chapter", "ch_02", "--dry-run")
        text = " ".join(human.output.split())
        assert "noh_kiyan" in text and "may change which" in text

    def test_a_dry_run_where_every_look_fits_names_none(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path)
        dry = regen(
            monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--dry-run", "--json"
        )
        assert json.loads(dry.stdout)["looks_selected"] == []

    def test_the_other_chapters_redrawn_are_counted(self, tmp_path, monkeypatch, names) -> None:
        root, before, prov = self._regen_last(tmp_path, monkeypatch, names)
        result = regen(
            monkeypatch, prov, root, names, "--chapter", "ch_02", "--yes", "--log-json"
        )
        assert result.exit_code == 0, result.output
        after = script_of(root)
        ch_01 = {
            s["scene_id"]: s["character_variants"]["noh_kiyan"]
            for s in before["chapters"][0]["scenes"]
        }
        now = {
            s["scene_id"]: s["character_variants"]["noh_kiyan"]
            for s in after["chapters"][0]["scenes"]
        }
        moved = sorted(k for k in ch_01 if ch_01[k] != now[k])
        assert moved, "the setup: ch_01 draws another look once ch_02 is replaced"
        finish = next(e for e in events(result) if e.get("event") == "run.finish")
        assert finish["rekeyed_images"] == len(moved)
        assert finish["looks_redrawn"] == len(moved)
        (carried,) = finish["looks_carried_changed"]
        noh = lambda script: next(  # noqa: E731
            c for c in script["characters"] if c["character_id"] == "noh_kiyan"
        )
        assert carried == {
            "character_id": "noh_kiyan",
            "was": [v["variant_id"] for v in noh(before)["variants"]],
            "now": [v["variant_id"] for v in noh(after)["variants"]],
        }
        assert carried["was"] != carried["now"]

    def test_an_earlier_builds_fold_notices_leave_with_a_kept_one(
        self, tmp_path, monkeypatch, names
    ) -> None:
        """An earlier build folded a fifth look into the fourth and said so in
        the chapter warnings. A kept regeneration refolds every record from
        the chapters' updates, so the notice describes nothing it holds, and
        the rewritten bundle's report used to repeat it all the same."""
        root = write(tmp_path)
        path = root / ".work" / "story_state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        legacy = (
            "ch_02 ledger: Noh Kiyan: a change of look in ch_02 (a burn) is past the 4"
            f"{LEGACY_LOOK_FOLD_MARK}v4, from ch_01"
        )
        state["chapter_warnings"] = [*state.get("chapter_warnings", []), legacy]
        path.write_text(json.dumps(state), encoding="utf-8")
        result = regen(monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--yes")
        assert result.exit_code == 0, result.output
        assert legacy not in state_of(root).chapter_warnings
        report = json.loads((root / "quality_report.json").read_text(encoding="utf-8"))
        assert legacy not in report["warnings"]

    def test_the_human_rendering_says_they_draw_another_look(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root, _, prov = self._regen_last(tmp_path, monkeypatch, names)
        result = regen(monkeypatch, prov, root, names, "--chapter", "ch_02", "--yes")
        assert result.exit_code == 0, result.output
        text = " ".join(result.output.split())
        assert "redrawn" in text and "now draw another look" in text
        assert "nothing they draw changed" not in text


class TestTheNotes:
    def test_they_reach_the_prompt_first_with_the_keeps(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path)
        prov = replacement()
        regen(monkeypatch, prov, root, names, "--chapter", "ch_01", "--notes", NOTE, "--yes")
        (prompt,) = prov.users("prose")
        assert "AT THE OPERATOR'S REQUEST" in prompt
        assert NOTE in prompt
        assert "keep: The first draft's lantern is blue" in prompt
        assert prompt.index(NOTE) < prompt.index("keep: The first draft's lantern is blue")
        assert "Chapter two's own fact" not in prompt, "the record before it, not after"
        assert state_of(root).regenerated[0].notes == NOTE

    def test_a_notes_file_is_read_without_its_byte_order_mark(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path)
        note = tmp_path / "note.txt"
        note.write_text(NOTE, encoding="utf-8-sig")
        result = regen(
            monkeypatch,
            replacement(),
            root,
            names,
            "--chapter",
            "ch_01",
            "--notes-file",
            str(note),
            "--dry-run",
            "--json",
        )
        assert json.loads(result.stdout)["notes"] == NOTE

    def test_both_or_too_long_are_refused(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path)
        note = tmp_path / "note.txt"
        note.write_text(NOTE, encoding="utf-8")
        both = regen(
            monkeypatch,
            replacement(),
            root,
            names,
            "--chapter",
            "ch_01",
            "--notes",
            NOTE,
            "--notes-file",
            str(note),
            "--dry-run",
            "--json",
        )
        assert both.exit_code == 2 and "not both" in json.loads(both.stdout)["detail"]
        long = regen(
            monkeypatch,
            replacement(),
            root,
            names,
            "--chapter",
            "ch_01",
            "--notes",
            "x" * (MAX_NOTES + 1),
            "--dry-run",
            "--json",
        )
        assert long.exit_code == 2
        assert f"at most {MAX_NOTES:,}" in json.loads(long.stdout)["detail"]


class TestARejectedReplacementKeepsTheDraft:
    def test_a_death_the_next_chapter_contradicts(self, tmp_path, monkeypatch, names) -> None:
        """ch_02 was written with Noh Kiyan alive; a replacement that kills
        him leaves ch_02's record refused — so it is discarded, exit 5."""
        alive = {"name": "Noh Kiyan", "location": "the gate"}
        root = write(
            tmp_path,
            ledger={
                "ch_01": [states("The first draft's lantern is blue")],
                "ch_02": [closes("what it wants", "0024", character_states=[alive])],
            },
        )
        before = tree(root)
        was = state_of(root)
        prov = replacement(ledger=states(deaths=["Noh Kiyan"]))
        result = regen(
            monkeypatch, prov, root, names, "--chapter", "ch_01", "--yes", "--log-json"
        )
        assert result.exit_code == 5, result.output
        now = state_of(root)
        assert now.chapters == was.chapters, "the draft stands in the checkpoint"
        assert {k: v for k, v in tree(root).items() if not k.startswith(".work/")} == {
            k: v for k, v in before.items() if not k.startswith(".work/")
        }, "and its bundle is not touched"
        (record,) = now.regenerated
        assert not record.kept and "ch_02" in record.reason
        assert now.costs["calls"] == was.costs["calls"] + 3, "the spend is still booked"
        finish = next(e for e in events(result) if e.get("event") == "run.finish")
        assert finish["outcome"] == "discarded" and finish["exit_code"] == 5
        assert events(result)[-1]["error"] == "StoryGenerationError"

    def test_more_contradictions_than_the_draft(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path)
        prov = replacement(audit=[AUDIT_BAD, AUDIT_BAD], prose=distinct("r"))
        prov.routes[("prose", "ch_01")] = [distinct("r"), distinct("s")]
        result = regen(monkeypatch, prov, root, names, "--chapter", "ch_01", "--yes")
        assert result.exit_code == 5
        assert "unresolved contradiction" in state_of(root).regenerated[0].reason

    def test_there_is_no_flag_to_keep_it_anyway(self) -> None:
        result = cli.invoke(app, ["regen-chapter", "--help"])
        assert "--keep-anyway" not in result.output
        assert "no flag to keep it anyway" in " ".join(result.output.split())


class TestWhatItRefusesForFree:
    def test_no_checkpoint(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path)
        (root / ".work" / "story_state.json").unlink()
        for flags in (["--dry-run", "--json"], ["--yes", "--json", "--dry-run"]):
            result = regen(
                monkeypatch, replacement(), root, names, "--chapter", "ch_01", *flags
            )
            assert result.exit_code == 2
            body = json.loads(result.stdout)
            assert body["error"] == "ConfigError" and "checkpoint" in body["detail"]
        plain = regen(monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--yes")
        assert plain.exit_code == 2 and "Traceback" not in plain.output

    def test_a_chapter_never_written(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path)
        result = regen(
            monkeypatch, replacement(), root, names, "--chapter", "ch_09", "--dry-run", "--json"
        )
        assert result.exit_code == 2
        detail = json.loads(result.stdout)["detail"]
        assert "ch_09 is not a chapter" in detail and "ch_01, ch_02" in detail

    def test_a_hand_edit_elsewhere_in_the_part(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path)
        data = script_of(root)
        data["chapters"][1]["scenes"][0]["narration"] = "An edit by hand to ch_02."
        (root / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        result = regen(
            monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--dry-run", "--json"
        )
        assert result.exit_code == 2
        assert "ch_02" in json.loads(result.stdout)["detail"]

    def test_a_hand_edit_to_the_chapter_itself_is_said_and_replaced(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path)
        data = script_of(root)
        data["chapters"][0]["scenes"][0]["narration"] = "An edit by hand to ch_01."
        (root / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        dry = regen(
            monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--dry-run", "--json"
        )
        assert json.loads(dry.stdout)["replaces_edits"] == ["ch_01"]
        result = regen(monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--yes")
        assert result.exit_code == 0, result.output
        assert opens(script_of(root)["chapters"][0]) == "r"

    def test_json_without_a_dry_run(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path)
        result = regen(monkeypatch, replacement(), root, names, "--chapter", "ch_01", "--json")
        assert result.exit_code == 2
        assert "--dry-run" in json.loads(result.stdout)["detail"]


class TestTheDryRun:
    def test_its_price_and_shape(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path)
        before = tree(root)
        prov = replacement()
        result = regen(
            monkeypatch, prov, root, names, "--chapter", "ch_01", "--dry-run", "--json"
        )
        assert result.exit_code == 0, result.output
        body = json.loads(result.stdout)
        assert prov.calls == [], "nothing is called"
        assert tree(root) == before, "nothing is written"
        assert body["command"] == "regen-chapter" and body["dry_run"] is True
        assert body["chapter"]["chapter_id"] == "ch_01"
        assert body["chapter"]["scene_ids"][0] == "0001"
        assert body["chapter"]["slot"][:12] == [f"{n:04d}" for n in range(1, 13)]
        per_chapter = MEASURED_USD["chapter"] + MEASURED_USD["ledger"] + MEASURED_USD["audit"]
        assert body["estimate"]["high"]["usd"] == pytest.approx(per_chapter, abs=0.01)
        assert body["estimate"]["scope"]["chapters_priced"] == 1
        assert body["confirmation"]["required"] is True
        assert body["confirmation"]["usd"] == body["estimate"]["high"]["usd"]
        assert body["writes"][0] == f"{root}/"
        assert body["writes"][-1].endswith("story_state.json")
        assert body["resume"] is False and body["removes"] == []
        assert body["checkpoint"]["chapters_written"] == 2
        assert body["repairs"]["max_regenerations"] == 2
        assert {"checkpoint", "chapter", "hand edits", "ceiling"} <= set(body["checks"])
        assert body["not_checked"] == []

    def test_the_human_rendering_says_the_same(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path)
        result = regen(
            monkeypatch,
            replacement(),
            root,
            names,
            "--chapter",
            "ch_01",
            "--notes",
            NOTE,
            "--dry-run",
        )
        out = " ".join(result.output.split())
        assert result.exit_code == 0
        assert "ch_01" in out and NOTE in out and "DRY RUN" in out
        assert "asks for $" in out and "--yes" in out

    def test_no_name_gate_is_not_checked(self, tmp_path, monkeypatch) -> None:
        root = write(tmp_path)
        monkeypatch.setattr("mnp_story.cli.get_provider", lambda name, **kw: replacement())
        result = cli.invoke(
            app,
            [
                "regen-chapter",
                str(root),
                "--chapter",
                "ch_01",
                "--no-name-gate",
                "--dry-run",
                "--json",
            ],
        )
        body = json.loads(result.stdout)
        assert body["not_checked"] == ["protected names"]
        assert "protected names" not in body["checks"]


class TestMoney:
    def test_a_price_above_the_ceiling_is_refused_before_the_call(
        self, tmp_path, monkeypatch, names
    ) -> None:
        root = write(tmp_path)
        for flags in (["--dry-run", "--json"], ["--yes", "--log-json"]):
            prov = replacement()
            result = regen(
                monkeypatch,
                prov,
                root,
                names,
                "--chapter",
                "ch_01",
                "--max-cost",
                "0.5",
                *flags,
            )
            assert result.exit_code == 9, result.output
            assert prov.calls == []
        assert state_of(root).regenerated == []

    def test_the_ceiling_is_this_regenerations_own(self, tmp_path, monkeypatch, names) -> None:
        """The checkpoint has already spent more than $2.50; a regeneration
        with that ceiling still runs, since it counts only its own spend."""
        root = write(tmp_path)
        path = root / ".work" / "story_state.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["costs"]["total_usd"] = 40.0
        path.write_text(json.dumps(raw), encoding="utf-8")
        result = regen(
            monkeypatch,
            replacement(),
            root,
            names,
            "--chapter",
            "ch_01",
            "--max-cost",
            "2.5",
            "--yes",
            "--log-json",
        )
        assert result.exit_code == 0, result.output
        finish = next(e for e in events(result) if e.get("event") == "run.finish")
        assert finish["spent_usd"] == pytest.approx(0.03)
        assert finish["story_spent_usd"] == pytest.approx(40.03)

    def test_with_no_terminal_it_needs_yes(self, tmp_path, monkeypatch, names) -> None:
        root = write(tmp_path)
        prov = replacement()
        result = regen(monkeypatch, prov, root, names, "--chapter", "ch_01", "--log-json")
        assert result.exit_code == 2
        last = events(result)[-1]
        assert last["event"] == "run.error" and "--yes" in last["detail"]
        assert prov.calls == [] and state_of(root).regenerated == []

    def test_a_failed_call_is_booked_into_the_checkpoint(
        self, tmp_path, monkeypatch, names
    ) -> None:
        # Never retried, so no retry waits: the failure is the call's end.
        from mnp_core.infra.errors import ProviderAuthError

        root = write(tmp_path)
        was = state_of(root).costs["calls"]
        prov = replacement(fail_prose_at=1, error=ProviderAuthError("refused"))
        result = regen(monkeypatch, prov, root, names, "--chapter", "ch_01", "--yes")
        assert result.exit_code == 4
        now = state_of(root)
        assert now.costs["calls"] > was
        assert now.chapters[0].scenes[0].narration.startswith("a "), "the draft stands"
        (record,) = now.regenerated
        assert not record.kept and "ProviderAuthError" in record.reason


class TestTheEventStream:
    def test_start_progress_spend_heartbeat_finish(self, tmp_path, monkeypatch, names) -> None:
        import time

        from mnp_story import heartbeat as hb

        monkeypatch.setattr(hb, "HEARTBEAT_S", 0.02)

        class Slow(Script):
            def complete_json(self, **kwargs):
                time.sleep(0.06)
                return super().complete_json(**kwargs)

        root = write(tmp_path)
        prov = Slow(
            prose={"ch_01": [distinct("r")]},
            ledger={"ch_01": [states("The regen's lantern is green")]},
            audit=[AUDIT_OK],
        )
        result = regen(
            monkeypatch, prov, root, names, "--chapter", "ch_01", "--yes", "--log-json"
        )
        assert result.exit_code == 0, result.output
        stream = events(result)
        kinds = [e.get("event") for e in stream]
        start = stream[kinds.index("run.start")]
        assert next(k for k in kinds if k) == "run.start"
        assert start["command"] == "regen-chapter" and start["chapter_id"] == "ch_01"
        assert "spend" in kinds and "heartbeat" in kinds
        chapter = next(e for e in stream if e.get("stage") == "chapter")
        assert (chapter["chapter_id"], chapter["done"], chapter["in_scope"]) == ("ch_01", 0, 1)
        finish = stream[kinds.index("run.finish")]
        assert kinds.index("run.finish") > max(
            i for i, k in enumerate(kinds) if k == "heartbeat"
        )
        assert finish["command"] == "regen-chapter" and finish["outcome"] == "kept"
        assert finish["exit_code"] == 0 and finish["spent_usd"] == pytest.approx(0.03)
        assert finish["scene_ids"][0] == "0001"


def test_it_is_described_as_paid_and_free_under_its_dry_run() -> None:
    doc = json.loads(cli.invoke(app, ["schema", "--json"]).stdout)
    spec = next(c for c in doc["commands"] if c["name"] == "regen-chapter")
    assert spec["cost"] == "paid, free under --dry-run"
    params = {p["name"]: p for p in spec["params"]}
    assert params["bundle"]["kind"] == "argument"
    assert params["chapter"]["required"] is True
    assert {"notes", "notes_file", "dry_run", "yes", "max_cost", "log_json"} <= set(params)
    assert "keep_anyway" not in params


def test_a_story_written_in_parallel_is_regenerated_too(tmp_path, monkeypatch, names) -> None:
    """The record before a chapter is the earlier arcs, then its own arc."""
    root = tmp_path / "story"
    prov = provider(
        prose={"ch_01": [distinct("a")], "ch_02": [distinct("b")]},
        ledger={
            "ch_01": [states("Arc one's fact")],
            "ch_02": [closes("what it wants", f"{1 + 2 * plan().scenes_per_chapter:04d}")],
        },
    )
    runner = build(
        prov,
        chapter_workers=2,
        state_path=root / ".work" / "story_state.json",
        budget=RunBudget(max_total_regenerations=6, max_gate_rounds=0),
        costs=CostTracker(),
    )
    result = runner.run(PREMISE)
    write_story(
        root,
        result,
        plan(),
        premise=PREMISE,
        generator="g",
        models=runner.models,
        gate_settings=gate_settings_for(runner.gate_config, policy="regenerate"),
    )
    second = [s.scene_id for s in result.chapters[1].scenes]
    prov2 = replacement(chapter="ch_02", ledger=closes("what it wants", second[0]))
    out = regen(monkeypatch, prov2, root, names, "--chapter", "ch_02", "--yes")
    assert out.exit_code == 0, out.output
    (prompt,) = prov2.users("prose")
    assert "Arc one's fact" in prompt, "the earlier arc its draft never saw"
    assert script_of(root)["chapters"][1]["scenes"][0]["scene_id"] == second[0]
