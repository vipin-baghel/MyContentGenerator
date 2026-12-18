"""Where a run is and what it has spent, on the event stream. PRD 12.5, 12.7.

The Run screen shows progress by pass — "chapter 3 of 10" — and spend against
the ceiling while a run goes. It sees only what `--log-json` streams (PRD
12.3), so both have to be in the events as fields:

* the position was only in `detail`, which is prose, so a supervisor would
  have had to parse "ch_03 (3/10): The Flooded Stair" back apart;
* spend moved only at pass boundaries, and a chapter is three calls and ten
  minutes — the stretch a ceiling is most likely to be crossed in;
* the parallel path reported no chapter at all.

All offline, against the scripted providers the runner tests use.
"""

from __future__ import annotations

import json

import pytest
from tests.test_parallel import run as run_arcs
from typer.testing import CliRunner

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.logs import enable_events
from mnp_core.models.results import Usage
from mnp_story.cli import _progress, _setup_logging, app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


def lines(stream: str) -> list[dict]:
    return [json.loads(line) for line in stream.splitlines() if line.strip()]


class Recorder:
    """An `on_progress` that keeps every beat with its fields."""

    def __init__(self) -> None:
        self.beats: list[tuple[str, str, dict]] = []

    def __call__(self, stage: str, detail: str, **fields) -> None:
        self.beats.append((stage, detail, fields))

    def of(self, stage: str) -> list[dict]:
        return [f for s, _, f in self.beats if s == stage]


class TestThePositionIsAField:
    def test_chapter_plans_say_which_arc_of_how_many(self) -> None:
        seen = Recorder()
        run_arcs(1, arcs=3, on_progress=seen)
        plans = seen.of("chapter_outline")
        assert [(f["arc_id"], f["index"], f["total"]) for f in plans] == [
            ("arc_1", 1, 3),
            ("arc_2", 2, 3),
            ("arc_3", 3, 3),
        ]

    def test_each_chapter_says_which_of_how_many(self) -> None:
        seen = Recorder()
        run_arcs(1, arcs=3, on_progress=seen)
        chapters = seen.of("chapter")
        assert [(f["chapter_id"], f["index"], f["total"]) for f in chapters] == [
            ("ch_01", 1, 3),
            ("ch_02", 2, 3),
            ("ch_03", 3, 3),
        ]
        # And still in the sentence, for the person at the terminal.
        first = next(d for s, d, _ in seen.beats if s == "chapter")
        assert first.startswith("ch_01 (1/3)")

    def test_the_parallel_path_reports_its_chapters_too(self) -> None:
        """It said "parallel" once and then nothing until every arc was done."""
        seen = Recorder()
        run_arcs(2, arcs=4, on_progress=seen)
        chapters = seen.of("chapter")
        assert sorted(f["chapter_id"] for f in chapters) == ["ch_01", "ch_02", "ch_03", "ch_04"]
        assert {f["total"] for f in chapters} == {4}
        [parallel] = seen.of("parallel")
        assert parallel == {"arcs": 4, "workers": 2}

    def test_progress_through_this_run_is_counted_apart_from_the_position(self) -> None:
        """`index` of `total` is where a chapter sits in the story; `done` of
        `in_scope` is how far this invocation is through what it buys."""
        seen = Recorder()
        run_arcs(1, arcs=3, on_progress=seen)
        assert [(f["done"], f["in_scope"]) for f in seen.of("chapter")] == [
            (0, 3),
            (1, 3),
            (2, 3),
        ]

    def test_a_run_through_one_part_counts_only_that_part(self) -> None:
        """ "Chapter 2 of 4" is still the story position; the bar is this run's."""
        from tests.test_parts import run as run_parts

        seen = Recorder()
        run_parts(parts=2, arcs=4, through_part=1, on_progress=seen)
        chapters = seen.of("chapter")
        assert [(f["index"], f["total"]) for f in chapters] == [(1, 4), (2, 4)]
        assert [(f["done"], f["in_scope"]) for f in chapters] == [(0, 2), (1, 2)]

    def test_parallel_progress_only_goes_up(self) -> None:
        """Workers visit the story out of order, so `index` jumps about."""
        seen = Recorder()
        run_arcs(2, arcs=4, on_progress=seen)
        chapters = seen.of("chapter")
        done = [f["done"] for f in chapters]
        assert done == sorted(done) and done[0] == 0 and max(done) <= 3
        assert {f["in_scope"] for f in chapters} == {4}

    def test_a_single_part_run_reports_its_gates(self) -> None:
        """Reported only for several parts, a clean single-part run never said
        its gates had run, and a supervisor finished it with them "to come"."""
        seen = Recorder()
        run_arcs(1, arcs=3, on_progress=seen)
        assert seen.of("gates") == [{"part": 1, "parts": 1}]
        [detail] = [d for s, d, _ in seen.beats if s == "gates"]
        assert detail == "3 chapters"

    def test_the_audit_counts_the_chapters_asked_for(self, story_bundle, monkeypatch) -> None:
        from tests.test_cli_json import CLEAN, Queued, inject

        inject(monkeypatch, Queued(CLEAN))
        result = runner.invoke(app, ["audit", str(story_bundle), "--log-json", "--yes"])
        assert result.exit_code == 0, result.output
        progress = [e for e in lines(result.stderr) if e.get("event") == "progress"]
        assert [(e["chapter_id"], e["index"], e["total"]) for e in progress] == [
            ("ch_01", 1, 2),
            ("ch_02", 2, 2),
        ]

    def test_the_fields_reach_the_stream(self, capsys) -> None:
        _setup_logging("WARNING", as_json=True)
        capsys.readouterr()
        _progress(
            "chapter", "ch_02 (2/5): x", CostTracker(), chapter_id="ch_02", index=2, total=5
        )
        [event] = lines(capsys.readouterr().err)
        assert (event["chapter_id"], event["index"], event["total"]) == ("ch_02", 2, 5)
        assert event["spent_usd"] == 0


class TestSpendIsReportedCallByCall:
    def test_the_tracker_tells_its_listener_after_every_call(self) -> None:
        heard: list[tuple[str, float, int]] = []
        costs = CostTracker(
            on_call=lambda c, stage: heard.append((stage, c.total_usd, c.calls))
        )
        costs.add(Usage(cost_usd=0.5, model="m"), stage="chapter")
        costs.add_failure(None, stage="ledger")
        costs.add_failure(Usage(cost_usd=0.25, model="m"), stage="audit")
        assert heard == [("chapter", 0.5, 1), ("ledger", 0.5, 2), ("audit", 0.75, 3)]

    def test_concurrent_calls_are_told_in_order(self) -> None:
        """Two workers booking at once reported the higher total first and the
        lower after it, so the running figure a supervisor keeps fell."""
        import threading

        heard: list[float] = []
        first_read = threading.Event()

        def slow_first(costs, stage):
            total = costs.total_usd
            if not heard and not first_read.is_set():
                first_read.set()
                threading.Event().wait(0.2)  # the other worker books meanwhile
            heard.append(total)

        costs = CostTracker(on_call=slow_first)
        a = threading.Thread(target=costs.add, args=(Usage(cost_usd=5.0, model="m"),))
        a.start()
        first_read.wait(5)
        costs.add(Usage(cost_usd=0.4, model="m"))
        a.join(5)
        assert heard == sorted(heard), heard
        assert heard[-1] == pytest.approx(5.4)

    def test_a_listener_that_raises_never_fails_the_call(self) -> None:
        def broken(costs, stage):
            raise RuntimeError("the listener fell over")

        costs = CostTracker(on_call=broken)
        costs.add(Usage(cost_usd=1.0, model="m"), stage="chapter")
        assert costs.total_usd == 1.0

    def test_every_paid_call_of_a_run_is_a_spend_event(self, tmp_path, monkeypatch) -> None:
        from tests.test_bible import AUDIT_CLEAN, bible_payload
        from tests.test_cli_json import Queued, inject
        from tests.test_outline import outline_payload

        inject(monkeypatch, Queued(bible_payload(), AUDIT_CLEAN, outline_payload()))
        result = runner.invoke(
            app,
            [
                "outline",
                "-p",
                "a courier who trades memories for speed",
                "-o",
                str(tmp_path / "o"),
                "--no-name-gate",
                "--arcs",
                "4-4",
                "--max-cost",
                "5",
                "--log-json",
                "--yes",
            ],
        )
        assert result.exit_code == 0, result.output
        spends = [e for e in lines(result.stderr) if e.get("event") == "spend"]
        assert [e["calls"] for e in spends] == [1, 2, 3]
        assert [e["spent_usd"] for e in spends] == pytest.approx([0.01, 0.02, 0.03])
        assert {e["max_cost"] for e in spends} == {5.0}
        assert all(e["stage"] for e in spends)
        # The terminal total agrees with the last running one.
        [finish] = [e for e in lines(result.stderr) if e.get("event") == "run.finish"]
        assert finish["spent_usd"] == spends[-1]["spent_usd"]

    def test_a_failed_call_is_a_spend_event_too(self, tmp_path, monkeypatch) -> None:
        """A timeout's cost is unknowable, and says so rather than vanishing."""
        from mnp_core.infra.errors import ProviderServerError
        from mnp_story.runner import StoryRunner

        def one_failure(self, *a, **k):
            self.costs.add_failure(None, stage="bible")
            raise ProviderServerError("529 overloaded")

        monkeypatch.setattr(StoryRunner, "run", one_failure)
        names = tmp_path / "names.txt"
        names.write_text("title: Some Published Series\n", encoding="utf-8")
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier who trades memories for speed",
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                str(names),
                "--yes",
                "--log-json",
            ],
        )
        assert result.exit_code == 4
        [spend] = [e for e in lines(result.stderr) if e.get("event") == "spend"]
        assert (spend["calls"], spend["failed_calls"], spend["unknown_cost_calls"]) == (1, 1, 1)

    def test_the_progress_line_shows_the_running_total(self, capsys) -> None:
        """The person at the terminal gets the same figure, a pass at a time."""
        _setup_logging("WARNING", as_json=False)
        costs = CostTracker(max_usd=20)
        costs.add(Usage(cost_usd=2.31, model="m"), stage="chapter")
        _progress("chapter", "ch_02 (2/5): The Door", costs)
        out = " ".join(capsys.readouterr().out.split())
        assert "ch_02 (2/5): The Door" in out
        assert "$2.31 spent of $20.00" in out

    def test_before_anything_is_spent_the_line_says_nothing_of_it(self, capsys) -> None:
        _setup_logging("WARNING", as_json=False)
        _progress("bible", "world, cast, power system", CostTracker())
        assert "spent" not in capsys.readouterr().out
