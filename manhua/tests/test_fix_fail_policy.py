"""`--gate-failure fail` does what PRD 6.8 says: any gate failure aborts.

It used to buy every repair `regenerate` buys — gate-round rewrites, crossing
repairs, audit-contradiction rewrites, reconciliation rewrites — then go on to
write every later part and only stamp the verdict `fail` at the end. Now:

1. It buys no repair `warn` does not buy (`StoryRunner.repairs`).
2. The first part to fail its gates is bundled and stamped `fail`, and no
   later part's prose is written, in both write paths; the run exits 11.
3. The failing part is not recorded as gated, so a resume under
   `regenerate` gates it again and may repair it before writing the rest,
   and a resume under `fail` stops at it again, buying nothing.
4. Both renderings say why it stopped (`run.finish.gate_stop`, a console
   line), and the pre-flights offer no repair the policy will not buy.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from tests.test_cli_json import _events_off, events, lines, names  # noqa: F401
from tests.test_parts import make_plan as parts_plan
from tests.test_parts import run as run_parts
from tests.test_parts import spread_deadlines
from tests.test_runner import (
    AUDIT_BAD,
    chapter_plans,
    full_provider,
    outline_payload,
    prose,
    runner,
)
from typer.testing import CliRunner

from mnp_story.cli import app
from mnp_story.runner import NO_REPAIR_POLICIES, RunBudget, StoryRunner
from mnp_story.state import StoryState

cli = CliRunner()


def roomy() -> RunBudget:
    """Rounds and rewrites to spare: whatever is not bought below is the
    policy's doing, not the budget's. A fresh one each run: it counts."""
    return RunBudget(max_total_regenerations=8, max_gate_rounds=2)


def closes(label: str, scene: str) -> dict:
    return {
        "protagonist_tier": "",
        "threads": [{"label": label, "status": "closed", "resolved_by_scene_id": scene}],
    }


#: Four one-chapter arcs in two parts, each part answering its own question:
#: structurally clean, so only the soft gates (the stub prose is uniform:
#: pacing, repetition) fail — the failures `fail` now aborts on too.
SOFT_ONLY = [
    {"protagonist_tier": ""},
    closes("question for part 1", "0012"),
    {"protagonist_tier": ""},
    closes("question for part 2", "0032"),
]


def two_parts(ledger=None):
    return full_provider(
        outline=[spread_deadlines(outline_payload(arcs=4), 2)],
        chapter_outline=[chapter_plans()],
        prose=[prose()],
        ledger=list(ledger or SOFT_ONLY),
    )


def rewrites(provider) -> list[str]:
    """Prose calls that were repairs: told a review failed, or a record
    contradicted, or a crossing missed."""
    return [
        u
        for u in provider.users("prose")
        if "FAILED REVIEW" in u or "CONTRADICTED THE RECORD" in u or "MUST FIX" in u
    ]


class TestThePolicyBuysNoRepair:
    def test_it_is_one_of_the_policies_that_buy_none(self) -> None:
        assert {"warn", "fail"} == NO_REPAIR_POLICIES

    def test_no_gate_round_rewrites(self) -> None:
        from tests.test_validate import CLOSES_THE_THREAD

        def run(policy):
            provider = full_provider(
                outline=[outline_payload(arcs=2)],
                ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
            )
            return provider, runner(provider, budget=roomy(), gate_policy=policy).run("p")

        _, repaired = run("regenerate")
        failed_by, failed = run("fail")
        assert repaired.regenerations > 0, "the stub prose fails soft gates"
        assert failed.regenerations == 0
        assert failed_by.count("prose") == 2, "one draft a chapter, nothing more"
        assert rewrites(failed_by) == []
        assert failed.gate_verdict == "fail"

    def test_no_audit_contradiction_rewrite(self) -> None:
        provider = full_provider(outline=[outline_payload(arcs=2)], audit=[AUDIT_BAD])
        result = runner(provider, budget=roomy(), gate_policy="fail").run("p")
        assert provider.count("prose") == 2
        assert result.regenerations == 0
        assert any(
            "unresolved contradiction(s) reported, not rewritten under --gate-failure fail" in w
            for w in result.warnings
        )

    def test_no_crossing_repair(self) -> None:
        provider = full_provider(
            outline=[outline_payload(arcs=2)], ledger=[{"protagonist_tier": "F"}]
        )
        result = runner(provider, budget=roomy(), gate_policy="fail").run("p")
        assert provider.count("prose") == 2
        assert any("planned crossing F -> E" in w for w in result.warnings)

    def test_no_reconciliation_rewrite(self) -> None:
        from tests.test_reconcile import build, contradicting
        from tests.test_reconcile import rewrites as reconcile_rewrites

        provider = contradicting()
        result = build(provider, gate_policy="fail").run("p")
        assert provider.count("reconcile") == 1, "the audit itself still runs"
        assert reconcile_rewrites(provider, "ch_02") == []
        assert result.regenerations == 0
        assert [f["chapter_id"] for f in result.reconciliation["unresolved"]] == ["ch_02"]


@pytest.mark.parametrize("workers", [1, 2], ids=["sequential", "parallel"])
class TestAFailingPartStopsTheRun:
    def test_no_later_part_is_written(self, workers) -> None:
        provider = two_parts()
        result = run_parts(
            provider=provider, gate_policy="fail", chapter_workers=workers, budget=roomy()
        )
        first, second = result.parts
        assert first.is_written and first.gate_verdict == "fail"
        assert not second.is_written and not second.chapters
        assert provider.count("prose") == len(first.plans), "part one's drafts only"
        assert result.gate_verdict == "fail"
        assert result.gate_stop == {
            "part": 1,
            "withheld": [2],
            "reason": (
                "--gate-failure fail: part 1 failed its gates, so no later part's prose "
                "was written (part(s) 2 left unwritten)"
            ),
        }

    def test_regenerate_still_writes_every_part(self, workers) -> None:
        result = run_parts(provider=two_parts(), chapter_workers=workers, budget=roomy())
        assert all(p.is_written for p in result.parts)
        assert result.gate_stop is None

    def test_the_failing_part_is_not_recorded_as_gated(self, workers, tmp_path) -> None:
        state = tmp_path / ".work" / "story_state.json"
        run_parts(
            provider=two_parts(),
            gate_policy="fail",
            chapter_workers=workers,
            budget=roomy(),
            state_path=state,
        )
        held = StoryState.model_validate_json(state.read_text(encoding="utf-8"))
        assert 1 not in held.parts_gated
        assert held.chapters, "part one's prose is checkpointed"

    def test_a_resume_under_fail_stops_again_and_buys_nothing(self, workers, tmp_path) -> None:
        state = tmp_path / ".work" / "story_state.json"
        run_parts(
            provider=two_parts(),
            gate_policy="fail",
            chapter_workers=workers,
            budget=roomy(),
            state_path=state,
        )
        again = two_parts()
        result = run_parts(
            provider=again,
            gate_policy="fail",
            chapter_workers=workers,
            budget=roomy(),
            state_path=state,
            resume=True,
        )
        assert again.count("prose") == 0
        assert result.gate_stop is not None and result.gate_stop["part"] == 1

    def test_a_resume_under_regenerate_repairs_it_and_writes_the_rest(
        self, workers, tmp_path
    ) -> None:
        state = tmp_path / ".work" / "story_state.json"
        first = run_parts(
            provider=two_parts(),
            gate_policy="fail",
            chapter_workers=workers,
            budget=roomy(),
            state_path=state,
        )
        part_one = {p.chapter_id for p in first.parts[0].plans}
        resumed = two_parts()
        result = run_parts(
            provider=resumed,
            chapter_workers=workers,
            budget=roomy(),
            state_path=state,
            resume=True,
        )
        assert all(p.is_written for p in result.parts)
        assert result.gate_stop is None
        repaired = [u for u in rewrites(resumed) if any(f"CHAPTER {c}:" in u for c in part_one)]
        assert repaired, "part one's gate rounds ran under the resume's policy"
        held = StoryState.model_validate_json(state.read_text(encoding="utf-8"))
        assert set(held.parts_gated) == {1, 2}


class TestSoftFailuresAbortToo:
    """ "Any gate failure aborts, including the soft ones" (PRD 6.8)."""

    def test_a_part_failing_only_soft_gates_stops_the_run(self) -> None:
        provider = two_parts()
        result = run_parts(provider=provider, gate_policy="fail", budget=roomy())
        first = result.parts[0]
        assert first.gates is not None
        assert not first.gates.structural_failures
        assert first.gates.soft_failures
        assert result.gate_stop is not None
        assert not result.parts[1].is_written

    def test_warn_carries_on_past_the_same_part(self) -> None:
        result = run_parts(provider=two_parts(), gate_policy="warn", budget=roomy())
        assert all(p.is_written for p in result.parts)
        assert result.gate_verdict == "pass_with_warnings"


class TestAPartAnEarlierRunDelivered:
    """Judged as the run's verdict judges it: by its own bundle.json."""

    def _runner(self, tmp_path):
        return StoryRunner(
            provider=full_provider(),
            plan=parts_plan(),
            gate_policy="fail",
            state_path=tmp_path / ".work" / "story_state.json",
        )

    def _part(self, verdict: str):
        return SimpleNamespace(number=1, is_written=True, delivered=True, gate_verdict=verdict)

    def _bundle(self, tmp_path, quality: str) -> None:
        folder = tmp_path / "part_01"
        folder.mkdir()
        (folder / "script.json").write_text("{}", encoding="utf-8")
        (folder / "bundle.json").write_text(
            json.dumps({"gates": {"quality": quality}}), encoding="utf-8"
        )

    def test_a_part_fixed_by_hand_and_validated_does_not_stop_it(self, tmp_path) -> None:
        self._bundle(tmp_path, "pass")
        part = self._part("fail")  # the checkpoint's copy still fails
        state = SimpleNamespace(force_cleanup=None)
        assert not self._runner(tmp_path)._stops_at(part, [part, part], state)

    def test_a_delivered_failure_stops_it(self, tmp_path) -> None:
        self._bundle(tmp_path, "fail")
        part = self._part("pass_with_warnings")
        state = SimpleNamespace(force_cleanup=None)
        assert self._runner(tmp_path)._stops_at(part, [part, part], state)


# ---------------------------------------------------------------------------
# The command: exit 11, why it stopped in both renderings, the pre-flight
# ---------------------------------------------------------------------------

PREMISE = "a courier who carries letters between rival lighthouse keepers"
#: `tests.test_parts.make_plan()`: two parts of two ten-minute chapters.
SHAPE = ["--duration", "20m", "--chapter-length", "10m", "--parts", "2", "--arcs", "4-4"]


def generate(tmp_path, names, monkeypatch, *flags, provider=None):  # noqa: F811
    stub = provider or two_parts()
    monkeypatch.setattr("mnp_story.cli.get_provider", lambda name, **kw: stub)
    return cli.invoke(
        app,
        [
            "generate",
            "-p",
            PREMISE,
            "-o",
            str(tmp_path / "out"),
            "--protected-names",
            names,
            *SHAPE,
            "--max-gate-rounds",
            "2",
            "--max-regenerations",
            "8",
            *flags,
        ],
    ), stub


class TestTheCommand:
    def test_it_exits_eleven_and_says_why_it_stopped(
        self,
        tmp_path,
        names,  # noqa: F811
        monkeypatch,
    ) -> None:
        result, _ = generate(
            tmp_path, names, monkeypatch, "--gate-failure", "fail", "--yes", "--log-json"
        )
        assert result.exit_code == 11, result.output
        [finish] = events(result, "run.finish")
        assert finish["exit_code"] == 11
        assert finish["verdict"] == "fail"
        assert finish["parts"] == [1]
        assert finish["pending_parts"] == [2]
        assert finish["gate_stop"]["part"] == 1
        assert finish["gate_stop"]["withheld"] == [2]
        assert finish["regenerations"] == 0
        closing = [e for e in lines(result.stderr) if e.get("error") == "StoryStructureError"]
        assert closing and "no later part's prose was written" in json.dumps(closing)
        assert (tmp_path / "out" / "part_01" / "script.json").is_file()
        assert not (tmp_path / "out" / "part_02").exists()
        manifest = json.loads(
            (tmp_path / "out" / "part_01" / "bundle.json").read_text(encoding="utf-8")
        )
        assert manifest["gates"]["quality"] == "fail"

    def test_the_console_says_it_too(self, tmp_path, names, monkeypatch) -> None:  # noqa: F811
        result, _ = generate(tmp_path, names, monkeypatch, "--gate-failure", "fail", "--yes")
        assert result.exit_code == 11
        text = " ".join(result.output.split())
        assert "stopped --gate-failure fail: part 1 failed its gates" in text
        assert "--resume --gate-failure regenerate" in text

    def test_a_regenerate_run_reports_no_stop(self, tmp_path, names, monkeypatch) -> None:  # noqa: F811
        result, _ = generate(tmp_path, names, monkeypatch, "--yes", "--log-json")
        [finish] = events(result, "run.finish")
        assert finish["gate_stop"] is None
        assert finish["parts"] == [1, 2]


class TestThePreflight:
    def _dry(self, tmp_path, names, monkeypatch, *flags):  # noqa: F811
        result, _ = generate(tmp_path, names, monkeypatch, "--dry-run", "--json", *flags)
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    @pytest.mark.parametrize("policy", sorted(NO_REPAIR_POLICIES))
    def test_no_repair_is_offered(self, policy, tmp_path, names, monkeypatch) -> None:  # noqa: F811
        repairs = self._dry(tmp_path, names, monkeypatch, "--gate-failure", policy)["repairs"]
        assert repairs["max_regenerations"] == 0
        assert repairs["gate_failure"] == policy
        assert repairs["priced_in"] > 0, "the measured figures carry them regardless"

    def test_regenerate_offers_its_budget(self, tmp_path, names, monkeypatch) -> None:  # noqa: F811
        repairs = self._dry(tmp_path, names, monkeypatch)["repairs"]
        assert repairs["max_regenerations"] == 8
        assert repairs["gate_failure"] == "regenerate"

    def test_the_console_says_none(self, tmp_path, names, monkeypatch) -> None:  # noqa: F811
        result, _ = generate(
            tmp_path, names, monkeypatch, "--dry-run", "--gate-failure", "fail"
        )
        text = " ".join(result.output.split())
        assert "none: --gate-failure fail buys no rewrite" in text
        assert "the first part to fail its gates stops it" in text

    def test_a_resume_prices_no_rewrite_of_the_failed_part_under_fail(
        self,
        tmp_path,
        names,  # noqa: F811
        monkeypatch,
    ) -> None:
        first, _ = generate(tmp_path, names, monkeypatch, "--gate-failure", "fail", "--yes")
        assert first.exit_code == 11, first.output
        strict = self._dry(tmp_path, names, monkeypatch, "--resume", "--gate-failure", "fail")
        assert strict["pending_gates"] == {"parts": [1], "rewrites_left": 0, "up_to_usd": 0.0}
        lenient = self._dry(tmp_path, names, monkeypatch, "--resume")
        assert lenient["pending_gates"]["parts"] == [1]
        assert lenient["pending_gates"]["rewrites_left"] == 8

    def test_regen_chapter_under_a_recorded_fail_offers_no_repair(
        self,
        tmp_path,
        names,  # noqa: F811
        monkeypatch,
    ) -> None:
        first, _ = generate(tmp_path, names, monkeypatch, "--gate-failure", "fail", "--yes")
        assert first.exit_code == 11, first.output
        result = cli.invoke(
            app,
            [
                "regen-chapter",
                str(tmp_path / "out"),
                "--chapter",
                "ch_01",
                "--protected-names",
                names,
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        body = json.loads(result.stdout)
        assert body["gate_policy"] == "fail"
        assert body["repairs"]["max_regenerations"] == 0
        assert body["repairs"]["worst_case_calls"] < body["estimate"]["high"]["calls"] + 2
