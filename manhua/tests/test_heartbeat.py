"""A heartbeat while a run is quiet. PRD NFR18, 10.6.

A chapter's prose call is eight to ten minutes of silence, and nothing on
the event stream said whether the run was slow or hung, or when it would
finish. NFR18 allows five minutes at most, with a completion count and a
projected finish. `Heartbeat` says where each worker is, how long its call
has been going, what has been spent and when the run should end — at least
every `HEARTBEAT_S` seconds, in both write paths, and never after the run's
terminal event.

All offline: the runs use the scripted stub, slowed a little.
"""

from __future__ import annotations

import json
import threading
import time

import pytest
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import generate

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.logs import enable_events
from mnp_core.models.results import Usage
from mnp_story import heartbeat as hb_module
from mnp_story.heartbeat import BeatingProvider, Heartbeat, unit_seconds


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Recorder:
    def __init__(self) -> None:
        self.beats: list[tuple[str, dict]] = []
        self.lock = threading.Lock()

    def __call__(self, message: str, fields: dict) -> None:
        with self.lock:
            self.beats.append((message, fields))


def heart(**kw) -> tuple[Heartbeat, Recorder, Clock]:
    said, clock = Recorder(), Clock()
    costs = kw.pop("costs", None) or CostTracker()
    return Heartbeat(costs=costs, say=said, clock=clock, **kw), said, clock


class TestWhatABeatCarries:
    def test_the_position_the_call_and_the_spend(self) -> None:
        costs = CostTracker()
        costs.add(Usage(cost_usd=1.25), stage="chapter")
        beat, said, clock = heart(costs=costs, planned_s=600, units={"chapter": 100})
        beat.at(
            "chapter",
            "ch_02 (2/5): The Stair",
            chapter_id="ch_02",
            index=2,
            total=5,
            done=1,
            in_scope=5,
            arc_id=None,
        )
        with beat.calling():
            clock.now += 42
            beat.beat()
        ((message, fields),) = said.beats
        assert fields["stage"] == "chapter"
        assert (fields["chapter_id"], fields["index"], fields["total"]) == ("ch_02", 2, 5)
        assert (fields["done"], fields["in_scope"]) == (1, 5)
        assert fields["in_call"] is True
        assert fields["call_s"] == 42
        assert fields["spent_usd"] == 1.25
        assert fields["calls"] == 1
        assert fields["projected_finish"] and fields["remaining_s"] is not None
        assert "42s into a call" in message

    def test_between_calls_it_still_beats(self) -> None:
        beat, said, clock = heart()
        beat.at("gates", "part 1/2: 5 chapters", part=1, parts=2)
        clock.now += 70
        beat.beat()
        ((_, fields),) = said.beats
        assert fields["in_call"] is False
        assert fields["stage_s"] == 70
        assert (fields["part"], fields["parts"]) == (1, 2)

    def test_a_call_that_raises_is_no_longer_in_flight(self) -> None:
        beat, said, _ = heart()
        with pytest.raises(RuntimeError), beat.calling():
            raise RuntimeError("provider fell over")
        beat.beat()
        assert said.beats[0][1]["in_call"] is False


class TestTheProjection:
    def test_it_starts_from_the_estimate(self) -> None:
        beat, said, clock = heart(planned_s=900, units={"chapter": 100})
        beat.at("chapter", "ch_01")
        clock.now += 10
        beat.beat()
        assert said.beats[0][1]["remaining_s"] == 900

    def test_it_follows_the_runs_own_pace(self) -> None:
        """Twice as fast as measured, it finishes in half the time left."""
        beat, said, clock = heart(planned_s=1000, units={"chapter": 100})
        beat.at("chapter", "ch_01")
        clock.now += 50
        beat.at("chapter", "ch_02")  # ch_01 done: 100 s of work in 50
        beat.beat()
        fields = said.beats[0][1]
        assert fields["pace"] == 0.5
        assert fields["remaining_s"] == 450

    def test_the_units_are_the_measured_seconds(self) -> None:
        units = unit_seconds(run_audit=False, run_originality=True)
        m = hb_module.MEASURED_SECONDS
        assert units["chapter"] == m["chapter"] + m["ledger"]
        assert units["bible"] == m["bible"] + m["originality"]


class TestWorkersAndStopping:
    def test_one_beat_per_call_in_flight(self) -> None:
        beat, said, _ = heart()
        started, release = threading.Barrier(3), threading.Event()

        def worker(chapter: str) -> None:
            beat.at("chapter", chapter, chapter_id=chapter)
            with beat.calling():
                started.wait()
                release.wait(5)

        threads = [threading.Thread(target=worker, args=(c,)) for c in ("ch_01", "ch_04")]
        for t in threads:
            t.start()
        started.wait()
        beat.beat()
        release.set()
        for t in threads:
            t.join()
        assert sorted(f["chapter_id"] for _, f in said.beats) == ["ch_01", "ch_04"]
        assert all(f["in_call"] for _, f in said.beats)

    def test_nothing_after_stop(self) -> None:
        said = Recorder()
        beat = Heartbeat(costs=CostTracker(), say=said, interval=0.01).start()
        deadline = time.monotonic() + 2
        while not said.beats and time.monotonic() < deadline:
            time.sleep(0.01)
        beat.stop()
        count = len(said.beats)
        time.sleep(0.1)
        beat.beat()
        assert count >= 1
        assert len(said.beats) == count

    def test_the_provider_marks_its_calls(self) -> None:
        beat, said, _ = heart()
        seen = []

        class Inner:
            name = "inner"

            def complete_json(self, **kw):
                beat.beat()
                seen.append(kw["model"])
                return "result"

        wrapped = BeatingProvider(Inner(), beat)
        assert wrapped.complete_json(model="m") == "result"
        assert wrapped.name == "inner"
        assert said.beats[0][1]["in_call"] is True


class Slow:
    """The scripted story, a tenth of a second a call."""

    name = "slow"

    def __init__(self) -> None:
        self.inner = parts_provider()

    def complete_json(self, **kwargs):
        time.sleep(0.1)
        return self.inner.complete_json(**kwargs)


def _stream(result) -> list[dict]:
    return [json.loads(line) for line in result.stderr.splitlines() if line.strip()]


class TestThroughTheCommand:
    @pytest.mark.parametrize("workers", ["1", "2"])
    def test_a_run_beats_until_its_end_and_not_after(
        self, monkeypatch, tmp_path, names, workers
    ) -> None:
        monkeypatch.setattr(hb_module, "HEARTBEAT_S", 0.03)
        result = generate(
            monkeypatch,
            Slow(),
            tmp_path / "out",
            names,
            "--yes",
            "--log-json",
            "--chapter-workers",
            workers,
        )
        assert result.exit_code in (0, 11), result.output
        stream = _stream(result)
        kinds = [e.get("event") for e in stream]
        beats = [i for i, k in enumerate(kinds) if k == "heartbeat"]
        assert beats, "no heartbeat at all"
        assert kinds.index("run.start") < beats[0]
        assert beats[-1] < kinds.index("run.finish")
        chapter_beats = [stream[i] for i in beats if stream[i]["stage"] == "chapter"]
        assert chapter_beats
        for fields in chapter_beats:
            assert fields["chapter_id"].startswith("ch_")
            assert {"index", "total", "spent_usd", "projected_finish", "in_call"} <= set(fields)

    def test_an_error_is_the_last_word(self, monkeypatch, tmp_path, names) -> None:
        from tests.test_every_ending_reported import Failing

        monkeypatch.setattr(hb_module, "HEARTBEAT_S", 0.02)

        class SlowFailing(Failing):
            def complete_json(self, **kwargs):
                time.sleep(0.1)
                return super().complete_json(**kwargs)

        result = generate(
            monkeypatch,
            SlowFailing(TypeError("boom"), on=6),
            tmp_path / "out",
            names,
            "--yes",
            "--log-json",
        )
        stream = _stream(result)
        assert any(e.get("event") == "heartbeat" for e in stream)
        assert stream[-1]["event"] == "run.error"

    def test_a_person_sees_it_too(self, monkeypatch, tmp_path, names) -> None:
        monkeypatch.setattr(hb_module, "HEARTBEAT_S", 0.03)
        result = generate(monkeypatch, Slow(), tmp_path / "out", names, "--yes")
        assert "heartbeat" in result.stdout

    def test_a_dry_run_has_none(self, monkeypatch, tmp_path, names) -> None:
        monkeypatch.setattr(hb_module, "HEARTBEAT_S", 0.001)
        result = generate(
            monkeypatch, Slow(), tmp_path / "out", names, "--dry-run", "--log-json"
        )
        assert result.exit_code == 0
        assert not [e for e in _stream(result) if e.get("event") == "heartbeat"]
