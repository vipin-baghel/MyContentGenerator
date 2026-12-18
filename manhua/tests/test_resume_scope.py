"""What a resume may buy without asking, and the ceiling it runs under. PRD 11.2.

A resume skips the cost confirmation because its spend was agreed when the
run began. It skipped it whatever the resume bought: `--through-part 1`
confirmed part one's prose, and the `--resume --through-part 2` the CLI
itself suggested next bought part two unasked — so did dropping
`--through-part`, turning an audit back on, or continuing an `outline`,
which agreed to about fifty cents. A checkpoint now records what was agreed
(`StoryState.agreed`), and a resume beyond it is priced and confirmed as a
new run is, or refused where nobody can confirm it.

The ceiling was not checkpointed either: a run stopped at `--max-cost 20`
and resumed with the command USAGE shows ran with no ceiling at all.

And an `outline` wrote no checkpoint, so the reviewed blueprint PRD 6.9 says
`generate --resume` continues could only be bought again, differently.

All offline: the CLI's backend is a scripted stub at $0.01 a call.
"""

from __future__ import annotations

import json

import pytest
from tests.test_parts import provider as parts_provider
from typer.testing import CliRunner

from mnp_core.infra.logs import enable_events
from mnp_story.cli import app
from mnp_story.state import StoryState

runner = CliRunner()
PREMISE = "a lamplighter who can relight dead stars, one memory at a time"
#: Four one-chapter arcs in two parts of two chapters: the story
#: `tests.test_parts` scripts, as `generate` is asked for it. No gate rounds,
#: so every call a test counts is one it asked for.
STORY = (
    "--duration",
    "20m",
    "--chapter-length",
    "10m",
    "--parts",
    "2",
    "--arcs",
    "4-4",
    "--max-gate-rounds",
    "0",
)
#: Planning: bible, originality, outline and four chapter plans.
PLANNING_CALLS = 7
#: Prose, ledger and audit.
CHAPTER_CALLS = 3


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def inject(monkeypatch, provider) -> None:
    monkeypatch.setattr("mnp_story.cli.get_provider", lambda name, **kw: provider)


def generate(monkeypatch, provider, out, names, *flags, premise=PREMISE, story=STORY):
    inject(monkeypatch, provider)
    return runner.invoke(
        app,
        ["generate", "-p", premise, "-o", str(out), "--protected-names", names, *story, *flags],
    )


def outline(monkeypatch, provider, out, names, *flags):
    inject(monkeypatch, provider)
    return runner.invoke(
        app,
        [
            "outline",
            "-p",
            PREMISE,
            "-o",
            str(out),
            "--protected-names",
            names,
            "--duration",
            "20m",
            "--chapter-length",
            "10m",
            "--parts",
            "2",
            "--arcs",
            "4-4",
            # A paid command with no terminal spends nothing without it.
            "--yes",
            *flags,
        ],
    )


def state_of(out) -> StoryState:
    path = out / ".work" / "story_state.json"
    return StoryState.model_validate_json(path.read_text(encoding="utf-8"))


def ran(result) -> bool:
    """The run went to the end: a clean verdict, or the structural failure the
    stub story always has (its threads are never closed)."""
    return result.exit_code in (0, 11)


class ConfirmSpy:
    """`_confirm_spend`, answering for the operator."""

    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.asked: list[dict] = []

    def __call__(
        self, run, *, reason="", unattended_needs_yes=False, ceiling_note="", losses=()
    ) -> None:
        import typer

        self.asked.append(
            {
                "usd": run.usd,
                "calls": run.calls,
                "reason": reason,
                "unattended_needs_yes": unattended_needs_yes,
                "ceiling_note": ceiling_note,
                "losses": list(losses),
            }
        )
        if not self.answer:
            raise typer.Exit(0)


def spy(monkeypatch, answer: bool) -> ConfirmSpy:
    confirm = ConfirmSpy(answer)
    monkeypatch.setattr("mnp_story.cli._confirm_spend", confirm)
    return confirm


def part_one(monkeypatch, tmp_path, names, *flags):
    """`--through-part 1`, confirmed: the first video of two."""
    out = tmp_path / "story"
    first = parts_provider()
    result = generate(monkeypatch, first, out, names, "--through-part", "1", "--yes", *flags)
    assert ran(result), result.output
    assert first.count("prose") == 2
    return out


# ---------------------------------------------------------------------------
# story-run-3: a resume that buys more than was agreed is confirmed first
# ---------------------------------------------------------------------------


class TestTheAgreementIsRecorded:
    def test_a_new_run_records_what_it_was_confirmed_for(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out = part_one(monkeypatch, tmp_path, names, "--max-cost", "5")
        agreed = state_of(out).agreed
        assert agreed is not None
        assert (agreed.scope, agreed.through_part, agreed.audit, agreed.max_cost) == (
            "prose",
            1,
            True,
            5.0,
        )

    def test_the_whole_story_is_recorded_as_every_part(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out = tmp_path / "story"
        assert ran(generate(monkeypatch, parts_provider(), out, names, "--yes"))
        assert state_of(out).agreed.through_part is None


class TestAResumeBeyondTheAgreement:
    def test_the_next_part_is_confirmed_at_the_price_of_what_it_adds(
        self, tmp_path, names, monkeypatch
    ) -> None:
        """The reproduction: `--resume --through-part 2` bought part two with
        no prompt at all."""
        out = part_one(monkeypatch, tmp_path, names)
        confirm = spy(monkeypatch, answer=False)
        second = parts_provider()
        result = generate(monkeypatch, second, out, names, "--resume", "--through-part", "2")
        assert result.exit_code == 0, result.output
        [asked] = confirm.asked
        assert "part 1" in asked["reason"] and "every part" in asked["reason"]
        assert asked["calls"] == 2 * CHAPTER_CALLS, "part two's two chapters, nothing else"
        assert asked["usd"] == pytest.approx(2 * (1.45 + 0.24 + 0.28))
        assert asked["unattended_needs_yes"] is True
        assert second.calls == [], "declined: nothing bought"
        assert not (out / "part_02").exists()

    def test_it_says_when_the_agreed_ceiling_stops_it_sooner(
        self, tmp_path, names, monkeypatch
    ) -> None:
        """The ceiling part one was given is inherited, and part two costs
        more than is left under it: said at the prompt, not found out."""
        out = part_one(monkeypatch, tmp_path, names, "--max-cost", "0.5")
        confirm = spy(monkeypatch, answer=False)
        generate(monkeypatch, parts_provider(), out, names, "--resume", "--through-part", "2")
        [asked] = confirm.asked
        assert "$0.50 ceiling (the checkpoint's)" in asked["ceiling_note"]
        assert "--max-cost" in asked["ceiling_note"]
        confirm.asked.clear()
        generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--resume",
            "--through-part",
            "2",
            "--max-cost",
            "10",
        )
        assert confirm.asked[0]["ceiling_note"] == ""

    def test_dropping_through_part_is_confirmed_too(self, tmp_path, names, monkeypatch) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        confirm = spy(monkeypatch, answer=False)
        result = generate(monkeypatch, parts_provider(), out, names, "--resume")
        assert result.exit_code == 0
        assert len(confirm.asked) == 1

    def test_unattended_it_is_refused_rather_than_taken_as_a_yes(
        self, tmp_path, names, monkeypatch
    ) -> None:
        """No terminal (CliRunner's stdin is not one): a new run proceeds as
        it always has, but a resume beyond its agreement needs --yes."""
        out = part_one(monkeypatch, tmp_path, names)
        second = parts_provider()
        result = generate(
            monkeypatch, second, out, names, "--resume", "--through-part", "2", "--log-json"
        )
        assert result.exit_code == 2
        errors = [
            json.loads(line)
            for line in result.stderr.splitlines()
            if line.strip() and json.loads(line).get("event") == "run.error"
        ]
        assert errors and "--yes" in errors[0]["detail"]
        assert second.calls == []

    def test_confirmed_it_buys_the_part_and_widens_the_agreement(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        second = parts_provider()
        result = generate(
            monkeypatch, second, out, names, "--resume", "--through-part", "2", "--yes"
        )
        assert ran(result), result.output
        assert second.count("prose") == 2
        assert state_of(out).agreed.through_part == 2
        assert (out / "part_02" / "script.json").is_file()

    def test_turning_the_audit_back_on_is_confirmed(self, tmp_path, names, monkeypatch) -> None:
        out = tmp_path / "story"
        # Planning is $0.07 and a chapter without its audit $0.02, so the
        # ceiling stops the run after ch_01.
        first = generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--no-audit",
            "--yes",
            "--max-cost",
            "0.085",
        )
        assert first.exit_code == 9, first.output
        confirm = spy(monkeypatch, answer=False)
        generate(monkeypatch, parts_provider(), out, names, "--resume", "--max-cost", "5")
        [asked] = confirm.asked
        assert "consistency audit" in asked["reason"]


class TestAResumeWithinTheAgreement:
    def test_it_is_not_asked_again(self, tmp_path, names, monkeypatch) -> None:
        """A crash, a ceiling stop: the documented recovery stays prompt-free."""
        out = tmp_path / "story"
        first = generate(
            monkeypatch, parts_provider(), out, names, "--yes", "--max-cost", "0.095"
        )
        assert first.exit_code == 9, first.output
        confirm = spy(monkeypatch, answer=False)
        second = parts_provider()
        result = generate(monkeypatch, second, out, names, "--resume", "--max-cost", "5")
        assert ran(result), result.output
        assert confirm.asked == []
        assert second.count("prose") == 3

    def test_a_narrower_resume_keeps_the_wider_agreement(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out = tmp_path / "story"
        assert (
            generate(
                monkeypatch, parts_provider(), out, names, "--yes", "--max-cost", "0.095"
            ).exit_code
            == 9
        )
        confirm = spy(monkeypatch, answer=False)
        result = generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--resume",
            "--through-part",
            "1",
            "--max-cost",
            "5",
        )
        assert ran(result), result.output
        assert confirm.asked == []
        assert state_of(out).agreed.through_part is None, "every part is still agreed"

    def test_a_resume_that_buys_nothing_is_not_asked(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        confirm = spy(monkeypatch, answer=False)
        result = generate(
            monkeypatch, parts_provider(), out, names, "--resume", "--through-part", "1"
        )
        assert ran(result), result.output
        assert confirm.asked == []

    def test_a_checkpoint_an_earlier_build_wrote_is_confirmed_once(
        self, tmp_path, names, monkeypatch
    ) -> None:
        """It records no agreement, so nothing it has not bought is known to be
        covered. Confirmed, it records one, and the next resume is not asked."""
        out = tmp_path / "story"
        assert (
            generate(
                monkeypatch, parts_provider(), out, names, "--yes", "--max-cost", "0.095"
            ).exit_code
            == 9
        )
        path = out / ".work" / "story_state.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw.pop("agreed")
        path.write_text(json.dumps(raw), encoding="utf-8")

        confirm = spy(monkeypatch, answer=True)
        assert (
            generate(
                monkeypatch,
                parts_provider(),
                out,
                names,
                "--resume",
                "--max-cost",
                "0.135",
            ).exit_code
            == 9
        )
        [asked] = confirm.asked
        assert "before a run recorded" in asked["reason"]
        assert state_of(out).agreed is not None
        again = spy(monkeypatch, answer=False)
        assert ran(
            generate(monkeypatch, parts_provider(), out, names, "--resume", "--max-cost", "5")
        )
        assert again.asked == []


# ---------------------------------------------------------------------------
# story-run-5: the ceiling is checkpointed
# ---------------------------------------------------------------------------


class TestTheCeilingIsCheckpointed:
    def _stopped(self, tmp_path, names, monkeypatch):
        out = tmp_path / "story"
        result = generate(
            monkeypatch, parts_provider(), out, names, "--yes", "--max-cost", "0.095"
        )
        assert result.exit_code == 9, result.output
        assert state_of(out).agreed.max_cost == pytest.approx(0.095)
        return out

    def test_a_resume_that_names_none_runs_under_the_agreed_one(
        self, tmp_path, names, monkeypatch
    ) -> None:
        """The reproduction: USAGE's own resume command ran with no ceiling."""
        out = self._stopped(tmp_path, names, monkeypatch)
        again = parts_provider()
        result = generate(monkeypatch, again, out, names, "--resume")
        assert result.exit_code == 9, result.output
        assert "the start of ch_02" in " ".join(result.output.split())
        assert again.count("prose") == 0

    def test_naming_one_replaces_it(self, tmp_path, names, monkeypatch) -> None:
        out = self._stopped(tmp_path, names, monkeypatch)
        again = parts_provider()
        assert ran(generate(monkeypatch, again, out, names, "--resume", "--max-cost", "5"))
        assert again.count("prose") == 3
        assert state_of(out).agreed.max_cost == 5.0

    def test_a_config_file_names_one_too(self, tmp_path, names, monkeypatch) -> None:
        out = self._stopped(tmp_path, names, monkeypatch)
        config = tmp_path / "run.yaml"
        config.write_text("llm:\n  max_cost: 5\n", encoding="utf-8")
        again = parts_provider()
        assert ran(
            generate(monkeypatch, again, out, names, "--resume", "--config", str(config))
        )
        assert again.count("prose") == 3

    def test_the_run_start_event_says_whose_it_is(self, tmp_path, names, monkeypatch) -> None:
        out = self._stopped(tmp_path, names, monkeypatch)
        result = generate(monkeypatch, parts_provider(), out, names, "--resume", "--log-json")
        [start] = [
            json.loads(line)
            for line in result.stderr.splitlines()
            if line.strip() and json.loads(line).get("event") == "run.start"
        ]
        assert start["max_cost"] == pytest.approx(0.095)
        assert start["ceiling_inherited"] is True

    def test_the_dry_run_says_so(self, tmp_path, names, monkeypatch) -> None:
        out = self._stopped(tmp_path, names, monkeypatch)
        result = generate(
            monkeypatch, parts_provider(), out, names, "--resume", "--dry-run", "--json"
        )
        assert result.exit_code == 0, result.output
        body = json.loads(result.stdout)
        assert body["ceiling"]["max_cost"] == pytest.approx(0.095)
        assert body["ceiling"]["projection"] == "over"
        assert body["checkpoint"]["ceiling_inherited"] is True
        assert body["checkpoint"]["agreed"]["max_cost"] == pytest.approx(0.095)
        human = " ".join(
            generate(
                monkeypatch, parts_provider(), out, names, "--resume", "--dry-run"
            ).output.split()
        )
        assert "(the checkpoint's; name --max-cost to change it)" in human


# ---------------------------------------------------------------------------
# story-run-18: `generate --resume` continues a reviewed outline
# ---------------------------------------------------------------------------


class TestAnOutlineIsContinued:
    def _outline(self, tmp_path, names, monkeypatch, *flags):
        out = tmp_path / "story"
        first = parts_provider()
        result = outline(monkeypatch, first, out, names, *flags)
        assert result.exit_code == 0, result.output
        return out, first

    def test_it_writes_a_checkpoint_agreed_for_the_outline_only(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out, _ = self._outline(tmp_path, names, monkeypatch, "--max-cost", "2")
        state = state_of(out)
        assert state.bible is not None and state.outline is not None
        assert state.plans == [] and state.chapters == []
        assert state.agreed.scope == "outline"
        assert state.agreed.max_cost == 2.0
        assert state.costs["total_usd"] == pytest.approx(0.03)
        assert set(state.models) == {"bible", "outline"}

    def test_the_resume_writes_the_story_from_the_reviewed_blueprint(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out, _ = self._outline(tmp_path, names, monkeypatch)
        reviewed = json.loads((out / "story_bible.json").read_text(encoding="utf-8"))
        second = parts_provider()
        result = generate(monkeypatch, second, out, names, "--resume", "--yes")
        assert ran(result), result.output
        assert second.count("bible") == 0, "the reviewed blueprint is not bought again"
        assert second.count("outline") == 0
        assert second.count("chapter_outline") == 4
        assert second.count("prose") == 4
        written = json.loads((out / "part_01" / "story_bible.json").read_text(encoding="utf-8"))
        assert written == reviewed

    def test_the_outlines_spend_is_the_storys(self, tmp_path, names, monkeypatch) -> None:
        out, _ = self._outline(tmp_path, names, monkeypatch)
        assert ran(generate(monkeypatch, parts_provider(), out, names, "--resume", "--yes"))
        index = json.loads((out / "story.json").read_text(encoding="utf-8"))
        calls = 3 + 4 + 4 * CHAPTER_CALLS
        assert index["spend"]["calls"] == calls
        assert index["spend"]["total_usd"] == pytest.approx(0.01 * calls)

    def test_the_prose_is_confirmed_first(self, tmp_path, names, monkeypatch) -> None:
        """An outline agreed to about fifty cents; the prose is the bill."""
        out, _ = self._outline(tmp_path, names, monkeypatch)
        confirm = spy(monkeypatch, answer=False)
        second = parts_provider()
        assert generate(monkeypatch, second, out, names, "--resume").exit_code == 0
        [asked] = confirm.asked
        assert "outline" in asked["reason"]
        assert asked["calls"] == 4 + 4 * CHAPTER_CALLS, "plans and prose, not the outline"
        assert second.calls == []

    def test_a_different_story_is_refused(self, tmp_path, names, monkeypatch) -> None:
        out, _ = self._outline(tmp_path, names, monkeypatch)
        story = tuple("30m" if s == "20m" else s for s in STORY)
        result = generate(
            monkeypatch, parts_provider(), out, names, "--resume", "--yes", story=story
        )
        assert result.exit_code == 2
        assert "different run" in result.output

    def test_a_different_model_for_a_pass_it_holds_is_refused(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out, _ = self._outline(tmp_path, names, monkeypatch)
        second = parts_provider()
        result = generate(
            monkeypatch, second, out, names, "--resume", "--yes", "--model", "claude-sonnet-5"
        )
        assert result.exit_code == 2
        assert "blueprint" in result.output and "claude-opus-5-5" in result.output
        assert second.calls == []

    def test_the_passes_it_has_not_run_choose_their_own_models(self, tmp_path, names) -> None:
        """Through the runner, where each pass's model can be set: an outline
        holds no chapter, so the chapter passes' models are free."""
        from tests.test_parts import make_plan

        from mnp_core.infra.costs import CostTracker
        from mnp_core.infra.retry import RetryConfig
        from mnp_story.gates import GateConfig
        from mnp_story.originality import ProtectedNames
        from mnp_story.runner import DEFAULT_MODEL, RunBudget, StoryRunner
        from mnp_story.state import Agreement, fingerprint

        path = tmp_path / ".work" / "story_state.json"
        plan = make_plan()
        full = parts_provider()
        held = StoryRunner(
            provider=full,
            plan=plan,
            costs=CostTracker(max_usd=0.035),
            retry=RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0),
            budget=RunBudget(max_gate_rounds=0),
            gate_config=GateConfig(),
            protected=ProtectedNames(entries=("Emberfall Saga",)),
            arcs_range=(4, 4),
            state_path=path,
        )
        from mnp_core.infra.errors import BudgetExceededError

        with pytest.raises(BudgetExceededError):
            held.run("premise")
        state = state_of(tmp_path)
        assert state.outline is not None and not state.chapters
        # Written as an outline would write it.
        state.agreed = Agreement(scope="outline")
        state.fingerprint = fingerprint("premise", plan, None, (4, 4))
        state.save(path)

        second = parts_provider()
        result = StoryRunner(
            provider=second,
            plan=plan,
            models={"chapter": "claude-sonnet-5", "ledger": "claude-sonnet-5"},
            costs=CostTracker(),
            retry=RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0),
            budget=RunBudget(max_gate_rounds=0),
            gate_config=GateConfig(),
            protected=ProtectedNames(entries=("Emberfall Saga",)),
            arcs_range=(4, 4),
            state_path=path,
            resume=True,
        ).run("premise")
        assert len(result.chapters) == 4
        saved = state_of(tmp_path)
        assert saved.models["chapter"] == "claude-sonnet-5"
        assert saved.models["bible"] == DEFAULT_MODEL


class TestAnOutlineDoesNotStrandAPaidRun:
    """It writes a checkpoint now, so it would replace one already in -o —
    and a checkpoint holding chapters is prose nobody could resume after."""

    def test_it_is_refused_for_free(self, tmp_path, names, monkeypatch) -> None:
        out = part_one(monkeypatch, tmp_path, names)
        before = (out / ".work" / "story_state.json").read_bytes()
        for flags in ((), ("--dry-run", "--json")):
            provider = parts_provider()
            result = outline(monkeypatch, provider, out, names, *flags)
            assert result.exit_code == 2, result.output
            assert "2 chapter(s) written" in " ".join(result.output.split())
            assert provider.calls == []
        assert (out / ".work" / "story_state.json").read_bytes() == before

    def test_an_outlines_own_checkpoint_is_replaced(self, tmp_path, names, monkeypatch) -> None:
        out = tmp_path / "story"
        assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0
        body = json.loads(
            outline(monkeypatch, parts_provider(), out, names, "--dry-run", "--json").stdout
        )
        assert body["checkpoint_replaced"] is True
        assert "checkpoint" in body["checks"]
        assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0


class TestEarlierCheckpointsStillResume:
    """Their fingerprint covered every model; they are accepted on it and
    pinned to the current identity, with their passes' models recorded."""

    @pytest.mark.parametrize("legacy", [False, True], ids=["with-parts", "before-parts"])
    def test_a_model_covering_fingerprint_is_accepted(self, tmp_path, legacy) -> None:
        from tests.test_parts import make_plan

        from mnp_story.runner import DEFAULT_MODELS
        from mnp_story.state import fingerprint, open_checkpoint

        plan = make_plan()
        path = tmp_path / ".work" / "story_state.json"
        old = fingerprint("premise", plan, DEFAULT_MODELS, (4, 4), legacy=legacy)
        StoryState(fingerprint=old, premise="premise").save(path)
        state = open_checkpoint(
            path, premise="premise", plan=plan, models=DEFAULT_MODELS, arcs_range=(4, 4)
        )
        assert state.fingerprint == fingerprint("premise", plan, None, (4, 4))

    def test_a_run_from_one_finishes(self, tmp_path) -> None:
        from tests.test_parts import run as run_parts

        from mnp_story.runner import DEFAULT_MODELS
        from mnp_story.state import fingerprint

        path = tmp_path / ".work" / "story_state.json"
        run_parts(through_part=1, state_path=path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        # As a build before this one wrote it.
        from tests.test_parts import make_plan

        raw["fingerprint"] = fingerprint("premise", make_plan(), DEFAULT_MODELS, (4, 4))
        for key in ("models", "agreed"):
            raw.pop(key)
        path.write_text(json.dumps(raw), encoding="utf-8")

        result = run_parts(state_path=path, resume=True)
        assert all(p.is_written for p in result.parts)
        saved = state_of(tmp_path)
        assert saved.models["chapter"] == DEFAULT_MODELS["chapter"]


class TestTheAgreementItself:
    def test_a_resume_within_it_keeps_its_scope_under_the_new_ceiling(self) -> None:
        from mnp_story.state import Agreement

        agreed = Agreement(through_part=None, audit=True, max_cost=20)
        narrower = Agreement(through_part=1, audit=False, max_cost=35)
        assert agreed.widened(narrower) == Agreement(through_part=None, audit=True, max_cost=35)

    def test_a_resume_beyond_it_widens_it(self) -> None:
        from mnp_story.state import Agreement

        agreed = Agreement(through_part=1, audit=False, max_cost=20)
        assert agreed.widened(Agreement(through_part=2, audit=True)).through_part == 2
        assert agreed.widened(Agreement(through_part=None)).through_part is None
        outline = Agreement(scope="outline", max_cost=1)
        prose = Agreement(through_part=1, max_cost=30)
        assert outline.widened(prose) == prose

    def test_the_models_are_checked_only_for_the_passes_held(self, tmp_path) -> None:
        from tests.test_parts import make_plan

        from mnp_story.runner import DEFAULT_MODELS
        from mnp_story.state import ResumeRefused, fingerprint, load_state

        plan = make_plan()
        path = tmp_path / "story_state.json"
        state = StoryState(fingerprint=fingerprint("p", plan, None, (4, 4)))
        state.save(path)
        other = {**DEFAULT_MODELS, "chapter": "claude-sonnet-5"}
        assert load_state(path, expect=state.fingerprint, models=other).chapters == []
        state.models = {"bible": "claude-opus-5"}
        from tests.test_bible import bible_payload

        from mnp_story.models import StoryBible

        state.bible = StoryBible.model_validate(bible_payload())
        state.save(path)
        with pytest.raises(ResumeRefused, match="blueprint written with claude-opus-5"):
            load_state(path, expect=state.fingerprint, models=DEFAULT_MODELS)
