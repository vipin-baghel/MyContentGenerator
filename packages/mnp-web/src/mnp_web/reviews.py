"""Reviews awaiting confirmation, and the one-time tokens that start them. PRD 12.6.

Submitting the New story form (or pressing Resume) does not start anything:
it pre-flights the run and records a **review** under a random token, then
redirects to `/review/<token>` (POST-redirect-GET, so a reload of the review
page is a harmless GET). Confirming posts that token back, and the token is
spent the moment it is claimed — before the run is started, under a lock —
so a double click, a reload of the confirmation, or Back and submit again can
never start a second run: the second request finds the token spent and is
sent to the run the first one started.

Kept in memory. A restart forgets every review, which is the right failure:
a confirmation given to a server that has since gone is not one to honour.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field

#: How long a review can be confirmed. Prices do not move by the minute, but
#: a review left open overnight is not one somebody is looking at.
REVIEW_TTL_S = 2 * 60 * 60
#: Spent tokens are remembered this long, so a late second click still finds
#: the run the first one started.
SPENT_TTL_S = 24 * 60 * 60
MAX_REVIEWS = 500


@dataclass
class Review:
    token: str
    command: str
    #: The request options, as `commands.build` takes them, max_cost included
    #: when one was given.
    options: dict
    #: The CLI's pre-flight payload, or None for a command without one.
    preflight: dict | None
    #: The figure a confirmation quotes (`launch.confirmation_usd`).
    usd: float | None
    #: `launch.policy(...)`: the suggested ceiling and the rest.
    policy: dict
    #: The ceiling this page states and prefills.
    ceiling: float | None
    #: The form as posted, to go back to it.
    values: dict = field(default_factory=dict)
    resumes_run_id: str | None = None
    #: Shown at the top: why this review exists (the price moved, …).
    notice: str | None = None
    #: `(url, label)` of the page it was opened from, for a review that did
    #: not come from the New story form (a regeneration, an audit): where
    #: its Back link and a refusal lead.
    back: tuple[str, str] | None = None
    created: float = field(default_factory=time.monotonic)
    spent: bool = False
    #: The run this token started, once it has.
    run_id: str | None = None
    #: Set when the confirmation that spent the token has finished, run or not.
    settled: threading.Event = field(default_factory=threading.Event, repr=False)

    def expired(self, now: float | None = None) -> bool:
        age = (now or time.monotonic()) - self.created
        return age > (SPENT_TTL_S if self.spent else REVIEW_TTL_S)


class Reviews:
    """The in-memory review store. Thread-safe: routes run in a threadpool."""

    def __init__(self) -> None:
        self._items: dict[str, Review] = {}
        self._lock = threading.Lock()

    def add(self, **fields) -> Review:
        review = Review(token=secrets.token_urlsafe(24), **fields)
        with self._lock:
            self._prune()
            self._items[review.token] = review
        return review

    def get(self, token: str) -> Review | None:
        with self._lock:
            review = self._items.get(token)
            if review is None or review.expired():
                return None
            return review

    def claim(self, token: str) -> tuple[Review | None, bool]:
        """`(review, first)`: `first` is True for exactly one caller per token."""
        with self._lock:
            review = self._items.get(token)
            if review is None or review.expired():
                return None, False
            if review.spent:
                return review, False
            review.spent = True
            # A spent token is kept longer than a pending one; restart its clock.
            review.created = time.monotonic()
            return review, True

    def settle(self, review: Review, run_id: str | None) -> None:
        with self._lock:
            review.run_id = run_id
        review.settled.set()

    def _prune(self) -> None:
        now = time.monotonic()
        for token in [t for t, r in self._items.items() if r.expired(now)]:
            del self._items[token]
        while len(self._items) >= MAX_REVIEWS:
            oldest = min(self._items.values(), key=lambda r: r.created)
            del self._items[oldest.token]


__all__ = ["REVIEW_TTL_S", "Review", "Reviews"]
