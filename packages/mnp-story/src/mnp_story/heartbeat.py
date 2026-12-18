"""A heartbeat while a run is quiet. PRD NFR18, 10.6.

A chapter's prose call is one silent call of eight to ten minutes, and the
event stream carried nothing between the `progress` before it and whatever
came after: a supervisor could not tell a slow call from a hung one, and no
event anywhere said when the run would finish. NFR18 allows five minutes of
silence at most and asks for a completion count and a projected finish.

`Heartbeat` runs a daemon thread that says, every `HEARTBEAT_S` seconds,
where the run is — the stage and position of the last `progress`, per worker
— how long the call in flight has been going, what has been spent, and when
the run should finish. The projection starts from the measured seconds per
pass the estimate uses (`estimate.MEASURED_SECONDS`) and is corrected by the
run's own pace once a pass has finished.

Thread-safe: parallel workers report positions and calls concurrently, and
every emission happens under the one lock `stop` takes, so once `stop` has
returned nothing more is said — the heartbeat never follows `run.finish` or
`run.error`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from mnp_core.infra.costs import CostTracker

from mnp_story.estimate import BACKEND_FACTORS, DERIVED_SECONDS, MEASURED_SECONDS

#: Seconds between heartbeats. NFR18 allows 300; a minute is what a person
#: watching a Run screen will wait before wondering.
HEARTBEAT_S = 60.0

#: `progress` stages that annotate the pass a run is in rather than begin
#: one: a compaction runs at the start of a chapter (PRD 6.6), so the
#: heartbeat goes on saying the chapter — the compaction's call is marked in
#: flight like any other (`BeatingProvider`) — and only its seconds are
#: counted done (`Heartbeat.aside`).
ASIDE_STAGES = frozenset({"compaction"})

#: The position fields a `progress` event carries (PRD 12.7 item 10), which a
#: heartbeat repeats so a supervisor reads one shape.
POSITION_FIELDS = (
    "index",
    "total",
    "chapter_id",
    "arc_id",
    "part",
    "parts",
    "done",
    "in_scope",
    "round",
    "rounds",
)


def unit_seconds(
    *, backend: str = "claude_cli", run_audit: bool = True, run_originality: bool = True
) -> dict[str, float]:
    """Measured seconds per unit of each `progress` stage that is one: a
    chapter is its prose, its ledger and its audit."""
    factor = BACKEND_FACTORS.get(backend, (1.0, 1.0))[1]
    m = MEASURED_SECONDS
    return {
        "bible": (m["bible"] + (m["originality"] if run_originality else 0.0)) * factor,
        "outline": m["outline"] * factor,
        "chapter_outline": m["chapter_outline"] * factor,
        "chapter": (m["chapter"] + m["ledger"] + (m["audit"] if run_audit else 0.0)) * factor,
        # One chapter's audit, the unit of `mnp-story audit`'s progress.
        "audit": m["audit"] * factor,
        # Derived, like their prices (`estimate.DERIVED_SECONDS`).
        "compaction": DERIVED_SECONDS["compaction"] * factor,
        "reconcile": DERIVED_SECONDS["reconcile"] * factor,
    }


@dataclass
class _Where:
    """What one worker thread is doing."""

    stage: str = ""
    detail: str = ""
    position: dict[str, object] = field(default_factory=dict)
    since: float = 0.0
    #: When the provider call in flight started, or None between calls.
    call_started: float | None = None


class Heartbeat:
    """Says where a run is, at least every `interval` seconds, until stopped.

    `say(message, fields)` renders one beat for a person and for the event
    stream. `planned_s` is the estimate's wall clock for what this
    invocation buys, and `units` the measured seconds per unit of the
    stages that are units of it (`unit_seconds`).
    """

    def __init__(
        self,
        *,
        costs: CostTracker,
        say: Callable[[str, dict[str, object]], None],
        planned_s: float = 0.0,
        units: Mapping[str, float] | None = None,
        interval: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.costs = costs
        self.say = say
        self.planned_s = max(0.0, float(planned_s))
        self.units = dict(units or {})
        self.interval = HEARTBEAT_S if interval is None else interval
        self.clock = clock
        self._lock = threading.Lock()
        self._where: dict[int, _Where] = {}
        self._last = 0
        self._expected_done = 0.0
        self._started = clock()
        self._stop = threading.Event()
        self._closed = False
        self._thread: threading.Thread | None = None

    # -- lifetime ---------------------------------------------------------------

    def start(self) -> Heartbeat:
        if self._thread is None and not self._closed:
            self._started = self.clock()
            self._thread = threading.Thread(
                target=self._beat, name="mnp-heartbeat", daemon=True
            )
            self._thread.start()
        return self

    def stop(self) -> None:
        """Stop for good. Idempotent; returns once no beat can follow."""
        self._stop.set()
        with self._lock:
            self._closed = True
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)

    @property
    def stopped(self) -> bool:
        return self._closed

    # -- what the run tells it ---------------------------------------------------

    def at(self, stage: str, detail: str = "", **position: object) -> None:
        """A `progress` beat from the calling thread: its previous unit is done."""
        now = self.clock()
        me = threading.get_ident()
        with self._lock:
            where = self._where.setdefault(me, _Where())
            self._expected_done += self.units.get(where.stage, 0.0)
            where.stage, where.detail, where.since = stage, detail, now
            where.position = {k: v for k, v in position.items() if k in POSITION_FIELDS}
            self._last = me

    def aside(self, stage: str) -> None:
        """A unit of `stage` done in passing (`ASIDE_STAGES`): counted, and
        the calling thread's position left where it was."""
        with self._lock:
            self._expected_done += self.units.get(stage, 0.0)

    def finished(self) -> None:
        """Every thread's current unit is done: the run has left its passes."""
        with self._lock:
            for where in self._where.values():
                self._expected_done += self.units.get(where.stage, 0.0)
                where.stage = ""

    @contextmanager
    def calling(self) -> Iterator[None]:
        """Marks a provider call in flight on the calling thread."""
        me = threading.get_ident()
        with self._lock:
            where = self._where.setdefault(me, _Where(since=self.clock()))
            where.call_started = self.clock()
            self._last = me
        try:
            yield
        finally:
            with self._lock:
                where.call_started = None

    # -- the beat ------------------------------------------------------------------

    def _beat(self) -> None:
        while not self._stop.wait(self.interval):
            self.beat()

    def beat(self) -> None:
        """One round of heartbeats: one per call in flight, else one for the
        run. Public so a test can drive it without a clock."""
        with self._lock:
            if self._closed:
                return
            now = self.clock()
            busy = [w for w in self._where.values() if w.call_started is not None]
            quiet = self._where.get(self._last) or next(iter(self._where.values()), _Where())
            projection = self._projection(now)
            for where in busy or [quiet]:
                self.say(*self._render(where, now, projection))

    def _projection(self, now: float) -> dict[str, object]:
        """Seconds left and the finish they imply: what the estimate has not
        yet been seen done, at the pace the run has kept so far."""
        elapsed = now - self._started
        if not self.planned_s:
            return {"elapsed_s": round(elapsed), "remaining_s": None, "projected_finish": None}
        done = self._expected_done
        pace = elapsed / done if done > 0 else 1.0
        remaining = max(self.planned_s - done, 0.0) * pace
        finish = datetime.now(UTC) + timedelta(seconds=remaining)
        return {
            "elapsed_s": round(elapsed),
            "remaining_s": round(remaining),
            "projected_finish": finish.isoformat(timespec="seconds"),
            "pace": round(pace, 2),
        }

    def _render(
        self, where: _Where, now: float, projection: dict[str, object]
    ) -> tuple[str, dict[str, object]]:
        in_call = where.call_started is not None
        call_s = round(now - where.call_started) if in_call else None
        quiet_s = round(now - where.since) if where.since else None
        stage = where.stage or "run"
        what = (
            f"{call_s}s into a call"
            if in_call
            else f"{quiet_s or 0}s since the last pass began"
        )
        finish = projection.get("projected_finish")
        message = f"{stage}: {where.detail or 'working'} — {what}" + (
            f"; finish about {finish}" if finish else ""
        )
        fields: dict[str, object] = {
            "stage": stage,
            "detail": where.detail,
            **where.position,
            "in_call": in_call,
            "call_s": call_s,
            "stage_s": quiet_s,
            **projection,
            "spent_usd": round(self.costs.total_usd, 4),
            "calls": self.costs.calls,
            "failed_calls": self.costs.failed_calls,
            "unknown_cost_calls": self.costs.unknown_cost_calls,
            # What the ceiling assumes those calls cost (`CostTracker.assumed_usd`).
            "assumed_usd": round(self.costs.assumed_usd, 4),
        }
        return message, fields


class BeatingProvider:
    """A provider whose every call is marked in flight on a `Heartbeat`.

    Wraps rather than hooks the runner, so both write paths, every pass and
    every retry are covered by the one place calls go through.
    """

    def __init__(self, inner: object, heartbeat: Heartbeat) -> None:
        self._inner = inner
        self._heartbeat = heartbeat

    def complete_json(self, **kwargs: object):
        with self._heartbeat.calling():
            return self._inner.complete_json(**kwargs)  # type: ignore[attr-defined]

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


__all__ = [
    "ASIDE_STAGES",
    "HEARTBEAT_S",
    "POSITION_FIELDS",
    "BeatingProvider",
    "Heartbeat",
    "unit_seconds",
]
