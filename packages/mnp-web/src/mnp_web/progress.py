"""What the Run screen shows, read from a run's event file. PRD 12.5 "Run", 12.7.

Progress by pass, spend against the ceiling, and the warnings and errors,
from the `--log-json` stream the child writes to `events.jsonl`. Everything
is read from event *fields* — `stage`, `index` of `total`, `chapter_id`,
`round`, `spent_usd`, `calls` — which the CLI emits for exactly this reader
(PRD 12.7); nothing is parsed back out of `detail`, which is prose, and
nothing about the story is computed here. A pass this module has never heard
of is still shown, under its own stage name, in the order it arrived.

The `heartbeat` event (NFR18) says, at least every minute while a run goes,
what is in flight — the pass, how long its call has been going — and when
the CLI projects the run to finish (`remaining_s`, `projected_finish`). The
latest round of them is shown as it is; nothing is extrapolated here. A run
whose events file has not grown for longer than NFR18 allows between
heartbeats is said to be possibly stalled (`stall`): the file's own mtime,
this machine's clock, so neither the child's timestamps nor a slow page
decides it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from mnp_core.infra.redaction import Redactor

from mnp_web.events import EventTail, to_record

#: The passes each command goes through, in order, with what to call them.
PASSES: dict[str, tuple[tuple[str, str], ...]] = {
    "generate": (
        ("bible", "Blueprint"),
        ("outline", "Arc outline"),
        ("chapter_outline", "Chapter plans"),
        ("chapter", "Chapters"),
        ("gates", "Gates and repairs"),
    ),
    "outline": (("bible", "Blueprint"), ("outline", "Arc outline")),
    "audit": (("audit", "Audit"),),
    "regen-chapter": (("chapter", "Chapter written again"), ("gates", "Gates")),
    # mnp-produce's run (a `produce` job), in the same vocabulary.
    "produce": (
        ("tts", "Narration"),
        ("characters", "Reference sheets"),
        ("images", "Scene images"),
        ("assembly", "Chapter renders"),
        ("publish", "Loudness, publishing and merge"),
    ),
    # mnp-produce's one-time installs, from the Settings screen.
    "kokoro-download": (("download", "Kokoro's model"),),
    "comfyui-install": (
        ("download", "Downloading ComfyUI"),
        ("unpack", "Unpacking ComfyUI"),
        ("models", "Downloading its models"),
    ),
}
#: Stages that annotate a run rather than being a pass of it. A `compaction`
#: (PRD 6.6) runs inside the chapter it is for, so it is a note under the
#: chapters, not a pass that would take them off the screen: made current, a
#: parallel run's chapter bar read full while its chapters were still going.
NOTE_STAGES = frozenset({"resume", "parallel", "parts", "compaction"})
#: Passes a run makes only sometimes, with what to call them: shown once
#: seen, never as "to come" or "not run here" on a run that had no need of
#: one. The reconciliation audit (PRD 6.9) runs only with parallel arcs, and
#: a production's motion clips only when switched on.
OCCASIONAL = {"reconcile": "Reconciliation across arcs", "motion": "Motion clips"}
#: The unit each counted pass counts.
UNITS = {
    "chapter_outline": "arc",
    "chapter": "chapter",
    "audit": "chapter",
    "reconcile": "arc",
    "tts": "scene",
    "characters": "sheet",
    "images": "image",
    "motion": "clip",
    "assembly": "scene",
    "publish": "chapter",
    "download": "MB",
    "models": "MB",
}
#: How many log lines a page renders; the rest are in events.jsonl.
MAX_LINES = 400
#: NFR18: no stage goes longer than this without a heartbeat. The CLI sends
#: one a minute; past this, the run may be stalled.
HEARTBEAT_LIMIT_S = 300.0
#: Heartbeats this close together are one round: one per call in flight.
_ROUND_S = 5.0

DONE, ACTIVE, PENDING, HALTED, SKIPPED = "done", "active", "pending", "halted", "skipped"


@dataclass
class Beat:
    """One `heartbeat`: what one call in flight, or the run, is doing."""

    stage: str
    label: str
    detail: str = ""
    #: Whether a provider call is in flight, and for how long it had been.
    in_call: bool = False
    call_s: int | None = None
    #: How long since the pass it is in began.
    stage_s: int | None = None
    #: Where in the story, as `progress` says it.
    chapter_id: str | None = None
    arc_id: str | None = None
    index: int | None = None
    total: int | None = None
    when: str = ""
    at: datetime | None = None


@dataclass
class Step:
    key: str
    label: str
    state: str = PENDING
    detail: str = ""
    #: Where the pass is in the story: "chapter 4 of 30".
    index: int | None = None
    total: int | None = None
    #: How far this run is through what it buys: `done` of `in_scope`. Not
    #: the same as the position under `--through-part`, on a resume, or with
    #: parallel workers, which visit the story out of order.
    done: int | None = None
    in_scope: int | None = None
    #: For the gates: the round and the most there can be.
    round: int | None = None
    rounds: int | None = None
    part: int | None = None
    parts: int | None = None
    seen: bool = False
    #: Everything this pass had to do is done: the run finished its work
    #: (`run.finish`, or the index says it succeeded), or parallel workers
    #: finished every chapter before the gates began. Otherwise a pass that
    #: is "done" has only been left for another — as a story in parts leaves
    #: its chapters for each part's gates — and its bar counts what it did.
    complete: bool = False

    @property
    def unit(self) -> str:
        return UNITS.get(self.key, "")

    @property
    def bar(self) -> tuple[int, int] | None:
        """`(value, max)` for a progress bar: this run's own count when the
        CLI reports one, else the position. None for a pass with neither.

        A pass the run moved on from finished the item it last reported —
        the pipeline reports the next pass only after the chapter is
        recorded — so that item counts, and no more: part one's gates of a
        two-part story are ten chapters of scope and five written, and a
        full bar there claimed the other five (and their price) were bought.
        """
        if self.in_scope:
            if self.state != DONE:
                value = self.done or 0
            elif self.complete:
                value = self.in_scope
            else:
                value = min((self.done or 0) + 1, self.in_scope)
            return (value, self.in_scope)
        if self.total:
            finished = self.state == DONE and self.complete
            return (self.total if finished else self.index or 0, self.total)
        return None


@dataclass
class Line:
    """One event, as the log shows it."""

    number: int
    when: str
    kind: str
    message: str
    #: info, warning or error: what colour, and whether it is a problem.
    level: str


@dataclass
class RunView:
    command: str
    steps: list[Step] = field(default_factory=list)
    start: dict | None = None
    finish: dict | None = None
    error: dict | None = None
    spent_usd: float | None = None
    calls: int | None = None
    failed_calls: int = 0
    unknown_cost_calls: int = 0
    #: The price the CLI assumed for those calls (`assumed_usd`), which its
    #: ceiling counts beside `spent_usd`; 0 from a CLI that reports none.
    assumed_usd: float = 0.0
    max_cost: float | None = None
    notes: list[str] = field(default_factory=list)
    problems: list[Line] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    #: Lines before `lines` that the page does not render.
    hidden_lines: int = 0
    #: The id of the last line read: the SSE stream continues after it.
    last_number: int = 0
    #: The stage of the latest progress event, in the order they arrived.
    current_key: str | None = None
    #: The run wrote its chapters with parallel workers, which finish every
    #: chapter before any part's gates (`parallel` note).
    parallel: bool = False
    #: The latest round of heartbeats — one per call in flight — or empty
    #: once a pass has begun since (they described the one before it).
    beats: list[Beat] = field(default_factory=list)
    #: How many heartbeats the run has sent; 0 from a CLI older than them.
    beat_count: int = 0
    #: The CLI's projection, from its latest heartbeat.
    remaining_s: float | None = None
    projected_finish: datetime | None = None
    pace: float | None = None
    #: When the events file last grew, by this machine's clock.
    written_at: datetime | None = None

    @property
    def current(self) -> Step | None:
        """The pass the run is in: the one it last reported, not the last one
        in the list it has reached. A story in parts goes back to its
        chapters after each part's gates, and read by list order the gates
        stayed current — "done" chapters — for the whole of parts 2 and 3."""
        return next((s for s in self.steps if s.key == self.current_key), None)

    @property
    def counted_usd(self) -> float | None:
        """What the ceiling counts: the spend reported and the price assumed
        for calls of unknown cost, as the CLI's own ceiling adds them."""
        if self.spent_usd is None:
            return None
        return self.spent_usd + self.assumed_usd

    @property
    def share_of_ceiling(self) -> float | None:
        """What the ceiling counts as a fraction of it, for a meter.
        Presentation only."""
        counted = self.counted_usd
        if counted is None or not self.max_cost:
            return None
        return max(0.0, counted / self.max_cost)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def instant(ts: object) -> datetime | None:
    """An event's ISO timestamp as an aware UTC datetime; None when absent."""
    if not isinstance(ts, str) or not ts:
        return None
    try:
        when = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC)


def clock(ts: object) -> str:
    """`13:22:07` from an event's ISO timestamp, in UTC; "" when absent."""
    when = instant(ts)
    return when.strftime("%H:%M:%S") if when else ""


def line_of(number: int, record: dict) -> Line:
    """How one record reads in the log. The Run screen's script mirrors this."""
    name = record.get("event")
    level = str(record.get("level") or "").upper()
    if name == "run.error" or level in ("ERROR", "CRITICAL"):
        tone = "error"
    elif level == "WARNING" or name == "output":
        tone = "warning"
    else:
        tone = "info"
    kind = name if isinstance(name, str) and name else (level.lower() or "log")
    return Line(number, clock(record.get("ts")), kind, str(record.get("message") or ""), tone)


def read_run(
    path: Path,
    command: str,
    redactor: Redactor,
    *,
    final: bool,
    max_cost: float | None = None,
) -> RunView:
    """Read the whole event file into a view. `final` once the run has ended,
    so a last line written without a newline is read too."""
    view = RunView(command=command, max_cost=max_cost)
    view.steps = [Step(key, label) for key, label in PASSES.get(command, ())]
    lines: list[Line] = []
    for number, text in EventTail(path).poll(final=final):
        record = to_record(text, redactor)
        view.last_number = number
        line = line_of(number, record)
        lines.append(line)
        if line.level != "info":
            view.problems.append(line)
        _apply(view, record)
    view.hidden_lines = max(0, len(lines) - MAX_LINES)
    view.lines = lines[-MAX_LINES:]
    try:
        view.written_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    except OSError:
        view.written_at = None
    if view.finish is not None or view.error is not None:
        # Nothing is in flight after the run's last word.
        view.beats = []
    _settle_states(view)
    return view


@dataclass(frozen=True)
class ReportedSpend:
    """What a run going now has reported spending, from its own events."""

    spent_usd: float
    calls: int | None = None
    unknown_cost_calls: int = 0
    #: The price the CLI assumed for those calls (`assumed_usd`): its
    #: ceiling counts it, and no reported figure includes it.
    assumed_usd: float = 0.0


def reported_spend(path: Path, command: str, redactor: Redactor) -> ReportedSpend | None:
    """The spend a run's event file has reported so far — the figure the Run
    screen shows, the highest reported — or None before its first. For the
    Library and Story screens, which have no bundle to read it from until
    the run writes one: the CLI puts `spent_usd` on every `progress`,
    `spend` and `heartbeat` event for exactly such a reader (PRD 12.7)."""
    view = read_run(path, command, redactor, final=False)
    if view.spent_usd is None:
        return None
    return ReportedSpend(view.spent_usd, view.calls, view.unknown_cost_calls, view.assumed_usd)


def _beat(view: RunView, record: dict) -> None:
    """A `heartbeat`: the latest round replaces the one before it."""
    view.beat_count += 1
    at = instant(record.get("ts"))
    stage = str(record.get("stage") or "run")
    step = next((s for s in view.steps if s.key == stage), None)
    beat = Beat(
        stage=stage,
        label=(
            step.label
            if step
            else OCCASIONAL.get(stage) or stage.replace("_", " ").capitalize()
        ),
        detail=str(record.get("detail") or ""),
        in_call=record.get("in_call") is True,
        call_s=_int(record.get("call_s")),
        stage_s=_int(record.get("stage_s")),
        chapter_id=_text(record.get("chapter_id")),
        arc_id=_text(record.get("arc_id")),
        index=_int(record.get("index")),
        total=_int(record.get("total")),
        when=clock(record.get("ts")),
        at=at,
    )
    first = view.beats[0].at if view.beats else None
    same_round = (
        at is not None and first is not None and abs((at - first).total_seconds()) <= _ROUND_S
    )
    view.beats = [*view.beats, beat] if same_round else [beat]
    remaining = _number(record.get("remaining_s"))
    view.remaining_s = remaining
    view.projected_finish = instant(record.get("projected_finish"))
    view.pace = _number(record.get("pace"))


def stall(
    view: RunView, now: datetime | None = None, *, started: datetime | None = None
) -> str:
    """Why a running run may be stalled, or "" (NFR18).

    The CLI sends a heartbeat at least every minute from `run.start` to its
    last event, so an events file that has not grown for longer than NFR18
    allows between heartbeats is a run that may have stopped moving — or a
    machine that slept. A CLI older than the heartbeat is silent through
    every long call, which is said as the other possibility, not as a stall.
    Only for a run still going: the caller asks only then.
    """
    now = now or datetime.now(UTC)
    last = view.written_at or started
    if last is None:
        return ""
    quiet = (now - last).total_seconds()
    if quiet <= HEARTBEAT_LIMIT_S:
        return ""
    minutes = int(quiet // 60)
    if view.beat_count:
        return (
            f"Nothing from the run for {minutes} minutes, not even a heartbeat: mnp-story "
            "sends one at least every minute while a run is going, and NFR18 allows "
            f"{int(HEARTBEAT_LIMIT_S // 60)} minutes at most. The run may be stalled — or "
            "this machine slept. If it stays silent, stop it and resume: the checkpoint "
            "keeps every finished chapter."
        )
    return (
        f"Nothing from the run for {minutes} minutes, and it has sent no heartbeat. "
        "mnp-story sends one at least every minute while a run is going, so either this "
        "mnp-story is older than the heartbeat — and a long call looks exactly like this "
        "— or the run is stalled."
    )


def _apply(view: RunView, record: dict) -> None:
    name = record.get("event")
    if name == "run.start":
        view.start = record
        if _number(record.get("max_cost")):
            view.max_cost = _number(record.get("max_cost"))
    elif name == "run.finish":
        view.finish = record
    elif name == "run.error":
        view.error = record
    elif name == "heartbeat":
        _beat(view, record)
    if (
        name in ("progress", "spend", "heartbeat", "run.finish", "run.error")
        and "spent_usd" in record
    ):
        spent = _number(record.get("spent_usd"))
        # The highest figure, not the latest: spend only grows within a run,
        # and a report written a moment late by another worker must not make
        # the page show it falling.
        if spent is not None and (view.spent_usd is None or spent >= view.spent_usd):
            view.spent_usd = spent
            view.calls = _int(record.get("calls"))
            view.failed_calls = _int(record.get("failed_calls")) or 0
            view.unknown_cost_calls = _int(record.get("unknown_cost_calls")) or 0
            # Additive: a record without it (an older CLI) assumed nothing.
            # It only grows too, so never shown falling.
            assumed = _number(record.get("assumed_usd")) or 0.0
            view.assumed_usd = max(view.assumed_usd, assumed, 0.0)
    if name == "spend" and _number(record.get("max_cost")):
        view.max_cost = _number(record.get("max_cost"))
    if name != "progress":
        return
    stage = record.get("stage")
    if not isinstance(stage, str) or not stage:
        return
    detail = str(record.get("detail") or "")
    if stage in NOTE_STAGES:
        view.notes.append(f"{stage}: {detail}")
        if stage == "parallel":
            view.parallel = True
        return
    # A pass has begun since the last heartbeats: they were about the one
    # before it. The projection they carried stands until the next.
    view.beats = []
    step = next((s for s in view.steps if s.key == stage), None)
    if step is None:
        step = Step(stage, OCCASIONAL.get(stage) or stage.replace("_", " ").capitalize())
        # Where it arrived: after the pass the run is in. Appended at the end,
        # a pass this list does not name (or names as occasional) marked every
        # known pass after it "not run here" — the gates, before they began.
        current = view.current
        at = view.steps.index(current) + 1 if current is not None else len(view.steps)
        view.steps.insert(at, step)
    step.seen = True
    step.detail = detail
    view.current_key = stage
    part = _int(record.get("part"))
    if part is not None and part != step.part:
        # A new part's beat: part 1's gate round is not part 2's.
        step.round = step.rounds = None
    for attr in ("index", "total", "done", "in_scope", "round", "rounds", "part", "parts"):
        value = _int(record.get(attr))
        if value is not None:
            setattr(step, attr, value)
    # A pass that has started means every pass before it in the list has
    # finished; the list is in the order the command runs them.
    for earlier in view.steps[: view.steps.index(step)]:
        if not earlier.seen:
            earlier.state = SKIPPED


def _settle_states(view: RunView) -> None:
    current = view.current
    for step in view.steps:
        if step.state == SKIPPED or not step.seen:
            continue
        step.state = DONE
        # Parallel workers write every chapter before the gates start, so a
        # chapter pass the gates followed is all written; sequentially it
        # may be only the first part's.
        step.complete = view.finish is not None or (
            view.parallel and step.key == "chapter" and step is not current
        )
    if view.finish is not None:
        _unreported(view)
    if current is None:
        return
    if view.finish is not None:
        current.state = DONE
    elif view.error is not None:
        current.state = HALTED
    else:
        current.state = ACTIVE


def _unreported(view: RunView) -> None:
    """A finished run has nothing still to come: a pass it never reported
    did not run in it — a resume that restored it, a part left for later."""
    for step in view.steps:
        if step.state == PENDING:
            step.state = SKIPPED


def mark_ended(view: RunView, *, succeeded: bool) -> None:
    """A run the index says has ended, whatever its stream last said: the
    pass it was in did not finish unless the run did."""
    current = view.current
    if current is not None and current.state == ACTIVE:
        current.state = DONE if succeeded else HALTED
    if succeeded:
        # A run that succeeded did all it set out to.
        for step in view.steps:
            step.complete = step.complete or step.state == DONE
        _unreported(view)


__all__ = [
    "HEARTBEAT_LIMIT_S",
    "NOTE_STAGES",
    "OCCASIONAL",
    "PASSES",
    "Beat",
    "Line",
    "ReportedSpend",
    "RunView",
    "Step",
    "clock",
    "instant",
    "line_of",
    "mark_ended",
    "read_run",
    "reported_spend",
    "stall",
]
