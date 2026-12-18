"""A call of unknown cost counts against the ceiling. PRD 10.5, G10, NFR13.

A timed-out call reports no usage, and `CostTracker.add_failure(None)` counted
it — `calls`, `failed_calls`, `unknown_cost_calls` — and added nothing the
ceiling compared: `exceeded` read `total_usd` alone. A run whose calls kept
timing out, each retried up to five times, spent API money or plan quota
that `--max-cost` never saw.

Now each such call is assumed at the measured price of its stage
(`estimate.assumed_call_usd`, through the tracker's `assume` hook), kept apart
as `assumed_usd` — never mixed into `total_usd`, which stays what providers
reported — counted by the ceiling, kept by the checkpoint and restored on a
resume, and reported beside the spend everywhere the spend is.

All offline: the CLI's backend is a scripted stub at $0.01 a call.
"""

from __future__ import annotations

import json
import threading

import pytest
from tests.test_failed_spend_checkpoint import FailsOn, saved, story_runner
from tests.test_heartbeat import heart
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import generate, state_of

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import BudgetExceededError, ProviderError
from mnp_core.infra.logs import enable_events
from mnp_core.models.bundle import Spend
from mnp_core.models.results import Usage
from mnp_story import estimate
from mnp_story.checkpoint_view import describe_checkpoint
from mnp_story.cli import _spend, _spend_line
from mnp_story.regen import story_spend
from mnp_story.state import StoryState, assumed_usd_of, record_spend


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def priced(usd: float):
    return lambda stage: usd


# ---------------------------------------------------------------------------
# The tracker
# ---------------------------------------------------------------------------


class TestTheTrackerAssumes:
    def test_a_ceiling_trips_on_timeouts_alone(self) -> None:
        """The reproduction: three timeouts and nothing reported, against a
        $1 ceiling. Before, `exceeded` stayed false however many there were."""
        costs = CostTracker(max_usd=1.0, assume=priced(0.4))
        costs.add_failure(None, stage="chapter")
        costs.add_failure(None, stage="chapter")
        assert not costs.exceeded
        assert costs.remaining_usd == pytest.approx(0.2)
        costs.add_failure(None, stage="chapter")
        assert costs.exceeded
        assert costs.remaining_usd == 0.0
        with pytest.raises(BudgetExceededError, match=r"about \$1\.20 assumed for 3 call"):
            costs.checkpoint(where="the start of ch_02")

    def test_reported_spend_stays_what_providers_reported(self) -> None:
        costs = CostTracker(assume=priced(0.4))
        costs.add(Usage(cost_usd=0.25, model="m"), stage="chapter")
        costs.add_failure(None, stage="chapter")
        assert costs.total_usd == pytest.approx(0.25)
        assert costs.assumed_usd == pytest.approx(0.4)
        assert costs.counted_usd == pytest.approx(0.65)
        assert costs.by_stage == {"chapter": pytest.approx(0.25)}

    def test_a_floor_is_assumed_only_for_what_it_lacks(self) -> None:
        costs = CostTracker(assume=priced(0.4))
        costs.add_failure(Usage(cost_usd=0.1, partial=True), stage="chapter")
        assert costs.total_usd == pytest.approx(0.1)
        assert costs.assumed_usd == pytest.approx(0.3)
        # A floor above the assumed price adds nothing, never a negative.
        costs.add_failure(Usage(cost_usd=0.9, partial=True), stage="chapter")
        assert costs.assumed_usd == pytest.approx(0.3)
        # A successful call on a model with no price is a floor too.
        costs.add(Usage(cost_usd=0.0, partial=True), stage="ledger")
        assert costs.assumed_usd == pytest.approx(0.7)
        assert costs.unknown_cost_calls == 3

    def test_a_known_failure_assumes_nothing(self) -> None:
        costs = CostTracker(assume=priced(0.4))
        costs.add_failure(Usage(cost_usd=0.2), stage="chapter")
        costs.add(Usage(cost_usd=0.2), stage="chapter")
        assert costs.assumed_usd == 0.0

    def test_with_no_hook_nothing_is_assumed(self) -> None:
        """`mnp_core` knows no prices: an owner that sets none gets the old
        behaviour, counted and not priced."""
        costs = CostTracker(max_usd=0.01)
        costs.add_failure(None, stage="chapter")
        assert costs.assumed_usd == 0.0 and not costs.exceeded

    def test_a_hook_that_fails_never_fails_the_call(self) -> None:
        def boom(stage: str) -> float:
            raise KeyError(stage)

        costs = CostTracker(assume=boom)
        costs.add_failure(None, stage="chapter")  # does not raise
        assert costs.unknown_cost_calls == 1 and costs.assumed_usd == 0.0

    def test_the_hook_is_told_the_stage(self) -> None:
        asked: list[str] = []
        costs = CostTracker(assume=lambda s: asked.append(s) or 0.1)
        costs.add_failure(None, stage="audit")
        costs.add_failure(Usage(cost_usd=0.01, partial=True), stage="ledger")
        assert asked == ["audit", "ledger"]

    def test_workers_lose_no_assumed_call(self) -> None:
        costs = CostTracker(assume=priced(0.01))

        def work() -> None:
            for _ in range(500):
                costs.add_failure(None, stage="chapter")

        threads = [threading.Thread(target=work) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert costs.unknown_cost_calls == 4000
        assert costs.assumed_usd == pytest.approx(40.0)

    def test_the_summary_is_still_the_contract_and_the_record_adds_it(self) -> None:
        """`summary()` is the bundle's `Spend`, which forbids any other key;
        the checkpoint keeps `record()`."""
        costs = CostTracker(assume=priced(0.4))
        costs.add_failure(None, stage="chapter")
        assert "assumed_usd" not in costs.summary()
        Spend.model_validate(costs.summary())
        assert costs.record()["assumed_usd"] == pytest.approx(0.4)
        assert {k: v for k, v in costs.record().items() if k != "assumed_usd"} == (
            costs.summary()
        )


# ---------------------------------------------------------------------------
# The assumed price
# ---------------------------------------------------------------------------


class TestTheAssumedPrice:
    @pytest.mark.parametrize(
        ("stage", "entry"),
        [
            ("bible", "bible"),
            ("bible_repair", "bible"),
            ("originality_audit", "originality"),
            ("outline", "outline"),
            ("outline_repair", "outline"),
            ("chapter_outline", "chapter_outline"),
            ("chapter_outline_repair", "chapter_outline"),
            ("chapter", "chapter"),
            ("ledger", "ledger"),
            ("ledger_repair", "ledger"),
            ("audit", "audit"),
        ],
    )
    def test_each_stage_is_priced_from_the_measured_table(self, stage, entry) -> None:
        assert estimate.assumed_call_usd(stage) == estimate.MEASURED_USD[entry]

    @pytest.mark.parametrize("stage", ["compaction", "reconcile"])
    def test_the_unmeasured_passes_from_the_derived_table(self, stage) -> None:
        assert estimate.assumed_call_usd(stage) == estimate.DERIVED_USD[stage]

    @pytest.mark.parametrize("stage", ["", "something_new", "nothing_repair"])
    def test_an_unknown_stage_is_the_measured_average_call(self, stage) -> None:
        assert estimate.assumed_call_usd(stage) == estimate.MEASURED_AVERAGE_CALL_USD
        assert 0.38 < estimate.MEASURED_AVERAGE_CALL_USD < 0.40

    def test_every_entry_is_a_priced_table_key(self) -> None:
        for stage in estimate.ASSUMED_STAGES.values():
            assert stage in {**estimate.MEASURED_USD, **estimate.DERIVED_USD}

    def test_every_stage_a_call_is_booked_under_has_an_entry(self) -> None:
        """The stages the passes actually book under, read from the source:
        every literal `stage=` given to `call_counted` or `generate_validated`
        anywhere in mnp_story. A pass added under a new stage name with no
        entry would be assumed at the average call, silently, however dear
        its calls are."""
        booked, computed = _booked_stages()
        assert booked, "no stage found: the walk is broken"
        # The one computed stage is `generate_validated`'s own repair name,
        # `<stage>_repair`, built from a literal counted here.
        assert computed == [("generate.py", "call_counted")], computed
        missing = sorted(
            stage
            for stage in booked
            if stage.removesuffix("_repair") not in estimate.ASSUMED_STAGES
        )
        assert not missing, f"booked with no ASSUMED_STAGES entry: {missing}"
        # The walk sees what the passes are known to book.
        assert {
            "bible",
            "bible_repair",
            "originality_audit",
            "outline",
            "outline_repair",
            "chapter_outline",
            "chapter",
            "ledger",
            "audit",
            "compaction",
            "reconcile",
        } <= booked

    def test_the_backend_factor_applies(self) -> None:
        cost_factor, _ = estimate.BACKEND_FACTORS["anthropic"]
        assert estimate.assumed_call_usd("chapter", "anthropic") == pytest.approx(
            estimate.MEASURED_USD["chapter"] * cost_factor
        )
        assume = estimate.assume_for("anthropic")
        assert assume("audit") == estimate.assumed_call_usd("audit", "anthropic")


def _booked_stages() -> tuple[set[str], list[tuple[str, str]]]:
    """Every string literal passed as `stage=` to `call_counted` or
    `generate_validated` in mnp_story's sources (both branches of a
    conditional included), and where a `stage=` was not a literal."""
    import ast
    from pathlib import Path

    import mnp_story

    root = Path(mnp_story.__file__).parent
    booked: set[str] = set()
    computed: list[tuple[str, str]] = []
    for source in sorted(root.rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name not in {"call_counted", "generate_validated"}:
                continue
            for keyword in node.keywords:
                if keyword.arg != "stage":
                    continue
                value = keyword.value
                # A literal, or `"a" if ... else "b"` of two.
                is_if = isinstance(value, ast.IfExp)
                choices = [value.body, value.orelse] if is_if else [value]
                if all(
                    isinstance(c, ast.Constant) and isinstance(c.value, str) for c in choices
                ):
                    booked.update(c.value for c in choices)
                else:
                    computed.append((source.relative_to(root).as_posix(), name))
    return booked, computed


# ---------------------------------------------------------------------------
# The checkpoint
# ---------------------------------------------------------------------------


class TestTheCheckpointKeepsIt:
    def test_a_save_and_a_restore_round_trip(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        costs = CostTracker(assume=priced(0.4))
        costs.add(Usage(cost_usd=0.2), stage="chapter")
        costs.add_failure(None, stage="chapter")
        StoryState(fingerprint="f", premise="p").save(path, costs=costs)
        assert saved(path)["costs"]["assumed_usd"] == pytest.approx(0.4)

        again = CostTracker(max_usd=0.5)
        StoryState.model_validate_json(path.read_text(encoding="utf-8")).restore_costs(again)
        assert again.total_usd == pytest.approx(0.2)
        assert again.assumed_usd == pytest.approx(0.4)
        assert again.exceeded, "a resume's ceiling counts what was assumed"

    def test_record_spend_keeps_it(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        StoryState(fingerprint="f", premise="p").save(path)
        costs = CostTracker(assume=priced(1.45))
        costs.add_failure(None, stage="chapter")
        record_spend(path, costs, regenerations_used=0, regenerations_skipped=[])
        assert saved(path)["costs"]["assumed_usd"] == pytest.approx(1.45)

    @staticmethod
    def _from_before(path, *, unknown: int) -> None:
        """The checkpoint at `path` as a build before `assumed_usd` wrote it:
        its calls of unknown cost counted, and no price assumed for them."""
        raw = saved(path)
        raw["costs"] = {
            "total_usd": 3.5,
            "calls": 9,
            "failed_calls": unknown,
            "unknown_cost_calls": unknown,
            "by_stage": {"chapter": 3.5},
            "by_model": {},
        }
        path.write_text(json.dumps(raw), encoding="utf-8")

    def test_an_old_checkpoints_unknown_calls_are_assumed_at_the_average(
        self, tmp_path
    ) -> None:
        """A checkpoint from before `assumed_usd` counted its timeouts and
        priced them at nothing; read as free, they were never counted by a
        resume's ceiling. Each is now the measured average call — in the
        resume, and in the checkpoint view."""
        path = tmp_path / ".work" / "story_state.json"
        StoryState(fingerprint="f", premise="p").save(path)
        self._from_before(path, unknown=2)
        average = estimate.MEASURED_AVERAGE_CALL_USD
        costs = CostTracker(max_usd=4.0)
        StoryState.model_validate_json(path.read_text(encoding="utf-8")).restore_costs(costs)
        assert costs.total_usd == pytest.approx(3.5)
        assert costs.assumed_usd == pytest.approx(2 * average)
        assert costs.exceeded, "$3.50 reported and two timeouts are over $4"
        spend = describe_checkpoint(tmp_path)["spend"]
        assert spend["assumed_usd"] == pytest.approx(2 * average, abs=1e-4)
        assert assumed_usd_of(saved(path)["costs"]) == pytest.approx(2 * average)

    def test_an_old_checkpoint_with_no_unknown_calls_assumes_nothing(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        StoryState(fingerprint="f", premise="p").save(path)
        self._from_before(path, unknown=0)
        costs = CostTracker()
        StoryState.model_validate_json(path.read_text(encoding="utf-8")).restore_costs(costs)
        assert costs.assumed_usd == 0.0
        assert describe_checkpoint(tmp_path)["spend"]["assumed_usd"] == 0.0

    def test_a_recorded_assumption_is_never_replaced(self) -> None:
        """Only an absent key is backfilled: a record that says 0 — a tracker
        with no hook — or any figure is taken as written."""
        assert assumed_usd_of({"unknown_cost_calls": 3, "assumed_usd": 0.0}) == 0.0
        assert assumed_usd_of({"unknown_cost_calls": 3, "assumed_usd": 1.2}) == 1.2
        assert assumed_usd_of({}) == 0.0
        assert assumed_usd_of(None) == 0.0

    def test_a_regenerations_story_total_backfills_it_too(self) -> None:
        before = {"total_usd": 5.0, "calls": 10, "unknown_cost_calls": 1}
        total = story_spend(before, CostTracker())
        assert total.assumed_usd == pytest.approx(estimate.MEASURED_AVERAGE_CALL_USD)

    def test_the_checkpoint_view_says_it(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        costs = CostTracker(assume=priced(0.4))
        costs.add_failure(None, stage="chapter")
        StoryState(fingerprint="f", premise="p").save(path, costs=costs)
        spend = describe_checkpoint(tmp_path)["spend"]
        assert spend["assumed_usd"] == pytest.approx(0.4)
        assert spend["unknown_cost_calls"] == 1

    def test_a_regenerations_story_total_carries_it(self) -> None:
        before = {"total_usd": 5.0, "calls": 10, "assumed_usd": 0.5}
        mine = CostTracker(assume=priced(1.45))
        mine.add_failure(None, stage="chapter")
        total = story_spend(before, mine)
        assert total.total_usd == pytest.approx(5.0)
        assert total.assumed_usd == pytest.approx(1.95)
        assert total.record()["assumed_usd"] == pytest.approx(1.95)


#: How long a choreographed step may wait before the test fails, not hangs.
PATIENCE_S = 60


class TimesOut(FailsOn):
    """Every prose call times out — no usage reported — and the rest of the
    scripted story answers; safe to call from several arcs at once.

    With `meet` set, the first `meet` prose calls each wait for the others
    before failing, so arcs written in parallel are all in their chapter's
    call before any failure is booked: which arc fails first, and whether a
    second arc began before the run was stopping, no longer depend on how
    the threads were scheduled.
    """

    def __init__(self, *, meet: int = 0) -> None:
        super().__init__(stage="prose", cost=None, error=ProviderError)
        self._lock = threading.Lock()
        self.meet = meet
        self._met = threading.Barrier(meet, timeout=PATIENCE_S) if meet > 1 else None

    def complete_json(self, *, system, user, schema, model, **kw):
        if self._classify(system, schema) == self.stage:
            with self._lock:
                self.seen += 1
                self.failures += 1
                nth = self.failures
            if self._met is not None and nth <= self.meet:
                self._met.wait()
            raise self.error(f"{self.stage} failed", usage=None)
        with self._lock:
            return super().complete_json(
                system=system, user=user, schema=schema, model=model, **kw
            )


class TestTheRunnerCountsIt:
    @pytest.mark.parametrize("workers", [1, 2], ids=["sequential", "parallel"])
    def test_a_run_of_timeouts_stops_at_the_ceiling(self, tmp_path, workers) -> None:
        """Timeouts on a chapter's prose, retried: with nothing reported the
        ceiling used to let every attempt through. Here the attempts are
        assumed at $0.50 against $1.00, and the run stops at the ceiling.

        In parallel both arcs' calls are in flight together (`TimesOut.meet`)
        and both time out — $1.00 assumed, the ceiling reached by the run's
        own failures. The run still ends on the failure that came first, the
        timeout, not on the ceiling it tripped in the other arc; and the
        resume meets the ceiling before its first call. Sequentially one
        timeout a run: the first resume times out once more, the second
        stops."""
        from mnp_core.infra.retry import RetryConfig

        path = tmp_path / ".work" / "story_state.json"
        provider = TimesOut(meet=workers)
        costs = CostTracker(max_usd=1.0, assume=priced(0.5))
        with pytest.raises(ProviderError):
            story_runner(
                provider,
                path,
                costs=costs,
                workers=workers,
                retry=RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0),
            ).run("premise")
        failures = provider.failures
        if workers == 1:
            assert failures == 1
        else:
            # Both arcs' calls, and a third arc's if a worker picked it up
            # before the run was stopping and before the second was booked.
            assert failures in (2, 3)
        # Every call booked by then is on the record: the run waited for
        # every worker before it saved and raised.
        assert saved(path)["costs"]["assumed_usd"] == pytest.approx(0.5 * failures)

        # Resumed until the ceiling stops it: before, every resume bought
        # another failing chapter call, without end.
        resumes_failing = 0
        while True:
            again = TimesOut()
            resumed = story_runner(
                again,
                path,
                costs=CostTracker(max_usd=1.0, assume=priced(0.5)),
                resume=True,
                workers=workers,
            )
            try:
                resumed.run("premise")
            except ProviderError:
                failures += again.failures
                resumes_failing += 1
                assert resumes_failing < 3, "the resumes never stopped at the ceiling"
                continue
            except BudgetExceededError as exc:
                assert "assumed" in str(exc)
                assert again.failures == 0 and again.calls == [], "nothing more is bought"
                break
            pytest.fail("a resume of timing-out prose finished")
        assert resumes_failing == (1 if workers == 1 else 0)
        assert failures * 0.5 >= 1.0
        assert saved(path)["costs"]["assumed_usd"] == pytest.approx(0.5 * failures)


# ---------------------------------------------------------------------------
# The CLI: the hook, the events, run.finish and the pre-flight
# ---------------------------------------------------------------------------


def _events(result) -> list[dict]:
    return [json.loads(line) for line in result.stderr.splitlines() if line.strip()]


class TestTheCliCountsAndSaysIt:
    def test_resumes_of_timing_out_prose_stop_at_the_ceiling(
        self, tmp_path, names, monkeypatch
    ) -> None:
        """Through `generate`: ch_01's prose never reports a cost, against a
        $2 ceiling. The hook is the measured chapter call, $1.45 each."""
        out = tmp_path / "story"
        chapter = estimate.MEASURED_USD["chapter"]
        first = FailsOn(stage="prose", cost=None)
        result = generate(
            monkeypatch, first, out, names, "--yes", "--max-cost", "2", "--log-json"
        )
        assert result.exit_code == 4, result.output
        assert state_of(out).costs["assumed_usd"] == pytest.approx(chapter)
        assert state_of(out).costs["total_usd"] == pytest.approx(0.07)
        events = _events(result)
        [error] = [e for e in events if e.get("event") == "run.error"]
        assert error["assumed_usd"] == pytest.approx(chapter)
        spends = [e for e in events if e.get("event") == "spend"]
        assert spends[-1]["assumed_usd"] == pytest.approx(chapter)
        assert spends[-1]["unknown_cost_calls"] == 1
        assert spends[-1]["spent_usd"] == pytest.approx(0.07)

        # The pre-flight of the resume counts it: $0.07 + $1.45 spent, and a
        # chapter's worth more is over $2.
        dry = generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--resume",
            "--max-cost",
            "2",
            "--dry-run",
            "--json",
        )
        assert dry.exit_code == 0, dry.output
        payload = json.loads(dry.stdout)
        assert payload["ceiling"]["assumed_usd"] == pytest.approx(chapter)
        assert payload["ceiling"]["spent_usd"] == pytest.approx(0.07)
        assert payload["ceiling"]["projection"] == "over"
        assert payload["checkpoint"]["assumed_usd"] == pytest.approx(chapter)

        second = FailsOn(stage="prose", cost=None)
        assert generate(monkeypatch, second, out, names, "--resume").exit_code == 4
        assert state_of(out).costs["assumed_usd"] == pytest.approx(2 * chapter)

        human = generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--resume",
            "--max-cost",
            "2",
            "--dry-run",
        )
        said = " ".join(human.output.split())
        assert "assumed for calls of unknown cost" in said
        assert "already spent" in said

        third = FailsOn(stage="prose", cost=None)
        result = generate(monkeypatch, third, out, names, "--resume")
        assert result.exit_code == 9, result.output
        assert third.calls == [] and third.failures == 0, "nothing more is bought"

    def test_the_pre_flight_backfills_an_old_checkpoint(
        self, tmp_path, names, monkeypatch
    ) -> None:
        """A checkpoint from before `assumed_usd`: its timed-out call is the
        measured average in the dry run's ceiling and checkpoint facts, as in
        the resume's own tracker and the checkpoint view."""
        out = tmp_path / "story"
        first = FailsOn(stage="prose", cost=None)
        assert generate(monkeypatch, first, out, names, "--yes").exit_code == 4
        path = out / ".work" / "story_state.json"
        raw = saved(path)
        assert raw["costs"].pop("assumed_usd") > 0
        assert raw["costs"]["unknown_cost_calls"] == 1
        path.write_text(json.dumps(raw), encoding="utf-8")

        dry = generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--resume",
            "--max-cost",
            "2",
            "--dry-run",
            "--json",
        )
        assert dry.exit_code == 0, dry.output
        payload = json.loads(dry.stdout)
        average = estimate.MEASURED_AVERAGE_CALL_USD
        assert payload["ceiling"]["assumed_usd"] == pytest.approx(average, abs=1e-4)
        assert payload["checkpoint"]["assumed_usd"] == pytest.approx(average, abs=1e-4)
        assert describe_checkpoint(out)["spend"]["assumed_usd"] == pytest.approx(
            average, abs=1e-4
        )

    def test_run_finish_and_the_heartbeat_carry_it(self, tmp_path, names, monkeypatch) -> None:
        out = tmp_path / "story"
        result = generate(monkeypatch, parts_provider(), out, names, "--yes", "--log-json")
        [finish] = [e for e in _events(result) if e.get("event") == "run.finish"]
        assert finish["assumed_usd"] == 0.0, "a run whose calls all reported assumes nothing"
        assert state_of(out).costs["assumed_usd"] == 0.0

        costs = CostTracker(assume=priced(0.4))
        costs.add_failure(None, stage="chapter")
        beat, said, _ = heart(costs=costs)
        beat.at("chapter", "ch_01")
        beat.beat()
        ((_, fields),) = said.beats
        assert fields["assumed_usd"] == pytest.approx(0.4)

    def test_the_console_and_the_payload_say_it(self) -> None:
        costs = CostTracker(assume=priced(1.45))
        costs.add(Usage(cost_usd=1.0), stage="chapter")
        costs.add_failure(None, stage="chapter")
        assert _spend_line(costs) == (
            "$1.00 over 2 calls plus about $1.45 assumed for 1 call(s) of unknown cost"
        )
        assert _spend(costs)["assumed_usd"] == pytest.approx(1.45)
        assert _spend(costs)["spent_usd"] == pytest.approx(1.0)
