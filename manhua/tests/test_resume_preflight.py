"""`generate --dry-run --resume`: the checks the resume makes, and its price.
PRD 12.7 items 4 and 11.

Two ways the free pre-flight disagreed with the paid run it reviews:

* It listed the checkpoint as passed having only seen that a file was
  there. A changed duration, `--chapter-workers 2` on a sequential run, or a
  file that would not parse all passed the review, and the confirmed run
  was then refused at once.
* It priced the whole story again — the blueprint, the outline, every
  chapter plan and the chapters the checkpoint already held — so a run
  stopped at chapter nine of ten was quoted $19.50 for a resume that buys
  about $1.80, and mnp-web's resume review quoted the same.

Offline: the stub bills $0.01 a call, and a dry run must make none.
"""

from __future__ import annotations

import json

import pytest
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import (
    CHAPTER_CALLS,
    generate,
    part_one,
)

from mnp_story.estimate import MEASURED_USD


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def dry(monkeypatch, out, names, *flags):
    provider = parts_provider()
    result = generate(monkeypatch, provider, out, names, "--resume", "--dry-run", *flags)
    assert provider.calls == [], "a dry run made a paid call"
    return result


def body(result) -> dict:
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


PER_CHAPTER = MEASURED_USD["chapter"] + MEASURED_USD["ledger"] + MEASURED_USD["audit"]


class TestTheChecksAreTheRunsChecks:
    """What the resume refuses, its pre-flight refuses, and never lists as passed."""

    def test_a_different_run_is_refused(self, tmp_path, names, monkeypatch) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        story = (
            "--duration",
            "30m",
            "--chapter-length",
            "10m",
            "--parts",
            "2",
            "--arcs",
            "4-4",
        )
        provider = parts_provider()
        result = generate(
            monkeypatch, provider, out, names, "--resume", "--dry-run", "--json", story=story
        )
        assert result.exit_code == 2
        error = json.loads(result.stdout)
        assert error["error"] == "ResumeRefused"
        assert "different run" in error["detail"]
        assert "checks" not in error

    def test_the_other_write_mode_is_refused(self, tmp_path, names, monkeypatch) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        result = dry(monkeypatch, out, names, "--chapter-workers", "2", "--json")
        assert result.exit_code == 2
        assert "--chapter-workers 1" in json.loads(result.stdout)["detail"]

    def test_a_file_that_will_not_read_is_refused(self, tmp_path, names, monkeypatch) -> None:
        out = tmp_path / "story"
        (out / ".work").mkdir(parents=True)
        (out / ".work" / "story_state.json").write_text("{ not json", encoding="utf-8")
        result = dry(monkeypatch, out, names, "--json")
        assert result.exit_code == 2
        assert "could not be read" in json.loads(result.stdout)["detail"]

    def test_a_different_model_is_refused(self, tmp_path, names, monkeypatch) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        result = dry(monkeypatch, out, names, "--model", "claude-sonnet-5", "--json")
        assert result.exit_code == 2
        assert "claude-opus-5-5" in json.loads(result.stdout)["detail"]

    def test_one_that_passes_is_listed_as_passed(self, tmp_path, names, monkeypatch) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        payload = body(dry(monkeypatch, out, names, "--through-part", "2", "--json"))
        assert "checkpoint" in payload["checks"]
        assert "checkpoint" not in payload["not_checked"]


class TestItPricesOnlyWhatIsLeft:
    def test_the_next_part_is_its_chapters_and_nothing_else(
        self,
        tmp_path,
        names,
        monkeypatch,
    ) -> None:
        """The reproduction: part one written, the next part quoted as four
        chapters plus all the planning."""
        out = part_one(monkeypatch, tmp_path, names)
        payload = body(dry(monkeypatch, out, names, "--through-part", "2", "--json"))
        estimate = payload["estimate"]
        assert estimate["scope"]["remaining_only"] is True
        assert estimate["scope"]["chapters_priced"] == 2
        for end in ("low", "high"):
            lines = {line["pass"]: line["calls"] for line in estimate[end]["lines"]}
            assert lines == {"chapter": 2, "ledger": 2, "audit": 2}
            assert estimate[end]["usd"] == pytest.approx(round(2 * PER_CHAPTER, 2))
            assert estimate[end]["arcs"] == 4, "the outline's arcs, no longer a range"
        assert payload["repairs"]["priced_in"] == 2  # ceil(0.6 * 2)

    def test_it_says_what_the_checkpoint_holds(self, tmp_path, names, monkeypatch) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        held = body(dry(monkeypatch, out, names, "--json"))["checkpoint"]
        assert held["chapters_written"] == 2
        assert (held["blueprint"], held["outline"], held["chapter_plans"]) == (True, True, 4)
        assert held["agreed"] == {
            "scope": "prose",
            "through_part": 1,
            "audit": True,
            "max_cost": None,
        }
        # No --max-cost named, so the agreed one applies — here, none.
        assert held["ceiling_inherited"] is True
        assert held["spent_usd"] == pytest.approx(0.13)
        named = body(dry(monkeypatch, out, names, "--max-cost", "5", "--json"))
        assert named["checkpoint"]["ceiling_inherited"] is False

    def test_planning_not_yet_done_is_priced(self, tmp_path, names, monkeypatch) -> None:
        """Stopped between two arcs' plans: the plans left, and every chapter."""
        out = tmp_path / "story"
        assert (
            generate(
                monkeypatch, parts_provider(), out, names, "--yes", "--max-cost", "0.035"
            ).exit_code
            == 9
        )
        payload = body(dry(monkeypatch, out, names, "--max-cost", "5", "--json"))
        lines = {line["pass"]: line["calls"] for line in payload["estimate"]["high"]["lines"]}
        assert lines == {"chapter_outline": 3, "chapter": 4, "ledger": 4, "audit": 4}

    def test_a_checkpoint_with_no_outline_prices_the_rest_of_the_run(
        self,
        tmp_path,
        names,
        monkeypatch,
    ) -> None:
        out = tmp_path / "story"
        assert (
            generate(
                monkeypatch, parts_provider(), out, names, "--yes", "--max-cost", "0.005"
            ).exit_code
            == 9
        )
        payload = body(dry(monkeypatch, out, names, "--max-cost", "5", "--json"))
        lines = {line["pass"]: line["calls"] for line in payload["estimate"]["high"]["lines"]}
        assert "bible" not in lines and "originality" not in lines
        assert lines["outline"] == 1 and lines["chapter_outline"] == 4
        assert lines["chapter"] == 4

    def test_the_ceiling_counts_the_spend_and_what_is_left(
        self,
        tmp_path,
        names,
        monkeypatch,
    ) -> None:
        """$0.13 spent and about $3.68 left: under a $4 ceiling, over $3.70,
        though the part alone would fit under either."""
        out = part_one(monkeypatch, tmp_path, names)
        left = round(2 * PER_CHAPTER, 2)
        under = body(
            dry(
                monkeypatch,
                out,
                names,
                "--through-part",
                "2",
                "--max-cost",
                str(left + 0.2),
                "--json",
            )
        )
        assert under["ceiling"]["projection"] == "under"
        over = body(
            dry(
                monkeypatch,
                out,
                names,
                "--through-part",
                "2",
                "--max-cost",
                str(left + 0.05),
                "--json",
            )
        )
        assert over["ceiling"]["projection"] == "over"

    def test_a_new_run_is_still_the_whole_story(self, tmp_path, names, monkeypatch) -> None:
        provider = parts_provider()
        result = generate(monkeypatch, provider, tmp_path / "new", names, "--dry-run", "--json")
        payload = body(result)
        assert payload["estimate"]["scope"]["remaining_only"] is False
        assert payload["confirmation"]["required"] is True
        assert payload["confirmation"]["usd"] == payload["estimate"]["high"]["usd"]


class TestItSaysWhetherTheResumeWillAsk:
    def test_beyond_the_agreement_for_how_much(self, tmp_path, names, monkeypatch) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        payload = body(dry(monkeypatch, out, names, "--through-part", "2", "--json"))
        confirmation = payload["confirmation"]
        assert confirmation["required"] is True
        assert "part 1" in confirmation["reason"]
        assert confirmation["usd"] == payload["estimate"]["high"]["usd"]
        assert confirmation["calls"] == 2 * CHAPTER_CALLS

    def test_within_it_not_at_all(self, tmp_path, names, monkeypatch) -> None:
        out = tmp_path / "story"
        assert (
            generate(
                monkeypatch, parts_provider(), out, names, "--yes", "--max-cost", "0.095"
            ).exit_code
            == 9
        )
        payload = body(dry(monkeypatch, out, names, "--max-cost", "5", "--json"))
        assert payload["confirmation"] == {
            "required": False,
            "usd": payload["estimate"]["high"]["usd"],
            "calls": 3 * CHAPTER_CALLS,
            "reason": None,
        }

    def test_the_person_is_told_the_same(self, tmp_path, names, monkeypatch) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        text = " ".join(dry(monkeypatch, out, names, "--through-part", "2").output.split())
        assert "only what it has left to buy" in text
        assert "it holds the blueprint, the arc outline, 4 chapter plan(s)" in text
        assert "is not covered by its run's confirmation" in text
        assert "checkpoint" in text.split("checks", 1)[1]
        within = " ".join(dry(monkeypatch, out, names, "--through-part", "1").output.split())
        assert "confirm none: within what its run was confirmed for" in within

    def test_the_price_is_the_one_the_prompt_quotes(self, tmp_path, names, monkeypatch) -> None:
        from tests.test_resume_scope import spy

        out = part_one(monkeypatch, tmp_path, names)
        quoted = body(dry(monkeypatch, out, names, "--through-part", "2", "--json"))
        confirm = spy(monkeypatch, answer=False)
        generate(monkeypatch, parts_provider(), out, names, "--resume", "--through-part", "2")
        [asked] = confirm.asked
        assert round(asked["usd"], 2) == quoted["confirmation"]["usd"]


class TestItSaysWhatItDoesAgainThatIsNotAChapter:
    """A part whose gate rounds were cut short is not recorded as gated, and
    the resume runs its rounds again. Priced at nothing — no chapter is left
    — its review said "nothing left to buy, no paid call", and the rounds
    then bought rewrites."""

    def _cut_short(self, monkeypatch, tmp_path, names):
        from mnp_story.state import StoryState

        out = part_one(monkeypatch, tmp_path, names)
        path = out / ".work" / "story_state.json"
        state = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        state.parts_gated = {}
        state.save(path)
        return out

    def test_the_rounds_it_runs_again_are_named_with_their_most(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out = self._cut_short(monkeypatch, tmp_path, names)
        payload = body(dry(monkeypatch, out, names, "--through-part", "1", "--json"))
        assert payload["estimate"]["high"]["usd"] == 0, "no chapter left to buy"
        pending = payload["pending_gates"]
        assert pending["parts"] == [1]
        assert pending["rewrites_left"] == payload["repairs"]["max_regenerations"]
        assert pending["up_to_usd"] == pytest.approx(
            round(pending["rewrites_left"] * PER_CHAPTER, 2)
        )
        assert payload["stale_reconciliation"] == []
        text = " ".join(dry(monkeypatch, out, names, "--through-part", "1").output.split())
        assert "written but never recorded as gated" in text

    def test_a_part_gated_already_is_none(self, tmp_path, names, monkeypatch) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        payload = body(dry(monkeypatch, out, names, "--through-part", "1", "--json"))
        assert payload["pending_gates"] is None
