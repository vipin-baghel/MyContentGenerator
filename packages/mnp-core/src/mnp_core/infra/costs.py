"""Running cost accounting and budget enforcement. PRD sections 10.5, NFR13.

Every billable call feeds its `Usage` in here, so the running total is always
derivable from state without re-querying a provider.

Budget stops are checkpointed, never immediate: a run halted mid-chapter leaves
a half-narrated chapter that is harder to reason about than a missing one.

A call whose cost nobody reported — a timeout — is not free, and a ceiling
that counted it as free could be outspent by a run whose calls keep timing
out. So the tracker keeps a second figure beside what providers reported,
`assumed_usd`: a price assumed for each such call by the `assume` hook its
owner sets, which the ceiling counts and no reported total ever includes.
"""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from mnp_core.infra.errors import BudgetExceededError
from mnp_core.models.results import Usage

log = logging.getLogger(__name__)


@dataclass
class CostTracker:
    """Accumulates spend and enforces a ceiling at checkpoint boundaries.

    One tracker is shared by every worker when arcs are written concurrently
    (`--chapter-workers`), and `total += cost` is a read-modify-write that the
    GIL does not make atomic. A lost update here is not a cosmetic reporting
    error: the ceiling is enforced against this number, so under-counting
    spends past a limit the operator set.
    """

    max_usd: float = 0.0  # 0 means unlimited
    total_usd: float = 0.0
    by_stage: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    by_model: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    #: Calls that raised, whatever they cost. Included in `calls`.
    failed_calls: int = 0
    #: Failed calls whose spend nobody reported, or reported only in part
    #: (`Usage.partial`) — a timeout kills the call mid-generation, and
    #: whatever it had billed by then is unknowable here, beyond the prompt a
    #: stream had already counted. Counted so a total is never presented as
    #: more complete than it is.
    unknown_cost_calls: int = 0
    #: The price assumed for those calls, by `assume`: the whole assumed
    #: price of a call that reported nothing, and what it lacks of it for one
    #: that reported a floor (`Usage.partial`). Kept apart from `total_usd`,
    #: which stays exactly what providers reported; the ceiling counts both
    #: (`exceeded`, `remaining_usd`), so a run whose calls keep timing out is
    #: stopped as one whose calls report their cost is.
    assumed_usd: float = 0.0
    #: The assumed price of one call of a stage, or None to assume nothing —
    #: the generic tracker knows no prices; its owner does (mnp-story sets
    #: it from its measured per-call figures). Called inside the booking
    #: lock, so it must not touch the tracker.
    assume: Callable[[str], float] | None = field(default=None, repr=False, compare=False)
    #: Called with the tracker and the call's stage after every call is
    #: booked, failed ones included. How a supervisor is shown spend call by
    #: call (PRD 12.7): a chapter is three calls and ten minutes, and a total
    #: that moves only between passes is stale for most of a run. Called
    #: outside the booking lock, so it may read the totals, and one call at a
    #: time (`_told`); one that raises is logged and never fails the call it
    #: was told about.
    on_call: Callable[[CostTracker, str], None] | None = field(
        default=None, repr=False, compare=False
    )
    #: Called with the tracker and the stage after a failed attempt is
    #: booked, after `on_call`. How a run gets a failure's spend into its
    #: checkpoint at once (`StoryRunner`): kept only here, it was lost the
    #: moment the process stopped, and a resume's ceiling never counted it.
    #: Like `on_call`, one that raises is logged and never fails the call.
    on_failure: Callable[[CostTracker, str], None] | None = field(
        default=None, repr=False, compare=False
    )
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    _telling: threading.RLock = field(
        default_factory=threading.RLock, repr=False, compare=False
    )

    def add(self, usage: Usage, *, stage: str = "") -> None:
        with self._lock:
            self._book(usage, stage)
            if usage.partial:
                # A floor: a backend that prices calls itself had no price.
                self.unknown_cost_calls += 1
                self._assume(stage, usage.cost_usd)
        self._told(stage)

    def add_failure(self, usage: Usage | None, *, stage: str = "") -> None:
        """Book an attempt that raised.

        Only successes used to reach the tracker, so every failed attempt —
        an error envelope that still carried `total_cost_usd`, a paid reply
        with no usable payload, a 900 s timeout — was invisible to the
        ceiling and to every reported total, which therefore under-counted
        exactly when a run was going wrong.

        One with no usage at all — a timeout — used to be counted and then
        ignored by the ceiling, which compared reported spend alone; it is
        now assumed at `assume`'s price for its stage (`assumed_usd`).
        """
        with self._lock:
            self.failed_calls += 1
            if usage is None:
                self.calls += 1
                self.unknown_cost_calls += 1
                self._assume(stage, 0.0)
            else:
                self._book(usage, f"{stage}_failed" if stage else "")
                if usage.partial:
                    # What it is known to have cost is booked — the ceiling
                    # counts it — and the rest is still unknown, so assumed.
                    self.unknown_cost_calls += 1
                    self._assume(stage, usage.cost_usd)
        self._told(stage)
        if self.on_failure is not None:
            try:
                self.on_failure(self, stage)
            except Exception:  # recording a failure must never fail the call
                log.exception("cost failure listener failed")

    def _assume(self, stage: str, known: float) -> None:
        """Assume the rest of a call's price: `assume(stage)` less the
        `known` floor it reported, never below nothing. Under the lock."""
        if self.assume is None:
            return
        try:
            price = float(self.assume(stage))
        except Exception:  # an unpriceable stage must never fail the call
            log.exception("assumed price for stage %r failed", stage)
            return
        self.assumed_usd += max(0.0, price - known)

    def _told(self, stage: str) -> None:
        if self.on_call is None:
            return
        # One listener call at a time. Two workers each booking and then
        # reading the total unlocked could report in the wrong order — the
        # higher total first, then the lower — and a reader that keeps the
        # latest figure would show spend going down. Serialised, each call
        # reads the total as it stands when its turn comes, and totals only
        # grow, so what it reports never falls.
        with self._telling:
            try:
                self.on_call(self, stage)
            except Exception:  # a report about a call must never fail the call
                log.exception("cost listener failed")

    def _book(self, usage: Usage, stage: str) -> None:
        self.total_usd += usage.cost_usd
        self.calls += 1
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        self.cached_input_tokens += usage.cached_input_tokens
        self.cache_write_tokens += usage.cache_write_tokens
        if stage:
            self.by_stage[stage] += usage.cost_usd
        if usage.model:
            self.by_model[usage.model] += usage.cost_usd

    @property
    def counted_usd(self) -> float:
        """What the ceiling counts: the reported spend and the assumed."""
        return self.total_usd + self.assumed_usd

    @property
    def exceeded(self) -> bool:
        return bool(self.max_usd) and self.counted_usd > self.max_usd

    @property
    def remaining_usd(self) -> float | None:
        return None if not self.max_usd else max(0.0, self.max_usd - self.counted_usd)

    def checkpoint(self, *, where: str) -> None:
        """Call at a pass boundary — before each planning pass and each
        chapter, and after each chapter. Raises if the ceiling has been passed."""
        if self.exceeded:
            assumed = (
                f" and about ${self.assumed_usd:.2f} assumed for "
                f"{self.unknown_cost_calls} call(s) of unknown cost"
                if self.assumed_usd
                else ""
            )
            raise BudgetExceededError(
                f"spent ${self.total_usd:.2f}{assumed} against a ceiling of "
                f"${self.max_usd:.2f} (stopped at {where}). "
                "Raise --max-cost and resume to continue."
            )

    def summary(self) -> dict[str, object]:
        """The spend as providers reported it: exactly the bundle contract's
        `Spend` (which forbids any other key), so never the assumed figure —
        `record()` adds that."""
        return {
            "total_usd": round(self.total_usd, 4),
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "failed_calls": self.failed_calls,
            "unknown_cost_calls": self.unknown_cost_calls,
            "by_stage": {k: round(v, 4) for k, v in sorted(self.by_stage.items())},
            "by_model": {k: round(v, 4) for k, v in sorted(self.by_model.items())},
        }

    def record(self) -> dict[str, object]:
        """`summary()` and `assumed_usd`: what a checkpoint keeps, so a
        resume's ceiling counts the calls of unknown cost an earlier
        invocation made (`StoryState.restore_costs`)."""
        return {**self.summary(), "assumed_usd": round(self.assumed_usd, 4)}
