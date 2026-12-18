"""Ctrl-C in the parallel path stops buying chapters. PRD 6.9 (money-6).

`_write_arcs_in_parallel` ran `list(pool.map(write_arc, arcs))` inside
`with ThreadPoolExecutor(...)`. An interrupt cancelled the arcs still queued,
but leaving the `with` block waited for the running workers, and each looped
through its whole arc with only the ceiling to stop it: a Ctrl-C at the first
chapter of two three-chapter arcs went on to buy all six. Now a worker
starts no chapter once the run is ending; one in flight is finished and kept.

These tests choreograph the threads rather than sleep and hope. The first
version slept 1.2 s a prose call and counted on the main thread seeing the
interrupt within it; under a loaded full suite the interrupt instead landed
inside `pool.submit` for the second arc — a real hole in the runner, pinned
below — and the test read the checkpoint while that arc's chapter was still
being bought. Each worker now registers itself before it buys anything, and
the run waits for every one that did.
"""

from __future__ import annotations

import _thread
import concurrent.futures
import json
import re
import threading

import pytest
from tests.test_parallel import NO_WAIT, LockedProvider
from tests.test_runner import (
    AUDIT_OK,
    LEDGER_OK,
    chapter_plans,
    make_plan,
    outline_payload,
    prose,
)

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import ProviderError
from mnp_story.gates import GateConfig
from mnp_story.originality import ProtectedNames
from mnp_story.runner import RunBudget, StoryRunner

#: How long a choreographed step may wait before the test fails rather than
#: hangs. Nothing waits this long when the runner behaves.
PATIENCE_S = 60
#: Each arc's first chapter: two three-chapter arcs.
FIRSTS = ("ch_01", "ch_04")


class Stages:
    """What the main thread has reached, seen through the pool it uses.

    The runner imports `ThreadPoolExecutor` and `wait` from
    `concurrent.futures` when it runs, so patching the module shows the test
    when it starts polling (every arc submitted) and when it shuts the pool
    down — which it does only after setting its stop flag.
    """

    def __init__(self, monkeypatch) -> None:
        self.polling = threading.Event()
        self.stopping = threading.Event()
        real_wait = concurrent.futures.wait
        stages = self

        def wait(*args, **kw):
            stages.polling.set()
            return real_wait(*args, **kw)

        class Pool(concurrent.futures.ThreadPoolExecutor):
            def shutdown(self, *args, **kw):
                stages.stopping.set()
                return super().shutdown(*args, **kw)

        monkeypatch.setattr(concurrent.futures, "wait", wait)
        monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", Pool)


class Choreographed(LockedProvider):
    """Both arcs' first chapters in flight at once; the first prose call does
    `on_first` once both have begun; and no prose call returns until the run
    is stopping, so no worker can reach its next chapter before the stop is
    set however slowly the main thread is scheduled."""

    def __init__(self, stopping: threading.Event, on_first) -> None:
        from tests.test_bible import AUDIT_CLEAN, bible_payload

        super().__init__(
            bible=[bible_payload()],
            originality=[AUDIT_CLEAN],
            outline=[outline_payload(arcs=2, chapters_per_arc=3)],
            chapter_outline=[chapter_plans(3)],
            prose=[prose()],
            ledger=[LEDGER_OK],
            audit=[AUDIT_OK],
        )
        self.stopping = stopping
        self.on_first = on_first
        self.prose_chapters: list[str] = []
        self.both_begun = threading.Barrier(2, timeout=PATIENCE_S)
        self._count = threading.Lock()

    def complete_json(self, **kw):
        if self._classify(kw["system"], kw["schema"]) != "prose":
            return super().complete_json(**kw)
        chapter = re.search(r"CHAPTER (ch_\d+):", kw["user"]).group(1)
        with self._count:
            self.prose_chapters.append(chapter)
            first = len(self.prose_chapters) == 1
        if chapter in FIRSTS:
            self.both_begun.wait()
        if first:
            self.on_first()
        assert self.stopping.wait(PATIENCE_S), "the run never stopped"
        return super().complete_json(**kw)


def story(provider, path) -> StoryRunner:
    return StoryRunner(
        provider=provider,
        plan=make_plan(6),
        costs=CostTracker(),
        retry=NO_WAIT,
        budget=RunBudget(max_gate_rounds=0),
        gate_config=GateConfig(),
        protected=ProtectedNames(entries=("Emberfall Saga",)),
        arcs_range=(2, 2),
        chapter_workers=2,
        state_path=path,
    )


def saved_chapters(path) -> list[str]:
    return [c["chapter_id"] for c in json.loads(path.read_text(encoding="utf-8"))["chapters"]]


def test_ctrl_c_starts_no_further_chapter(tmp_path, monkeypatch) -> None:
    path = tmp_path / ".work" / "story_state.json"
    stages = Stages(monkeypatch)

    def ctrl_c() -> None:
        # Once every arc is submitted and the main thread is waiting on them:
        # a Ctrl-C there is the case this test is about (one landing inside
        # `pool.submit` is the last test below).
        assert stages.polling.wait(PATIENCE_S), "the runner never waited on its arcs"
        _thread.interrupt_main()

    provider = Choreographed(stages.stopping, on_first=ctrl_c)
    with pytest.raises(KeyboardInterrupt):
        story(provider, path).run("premise")
    # Each arc's first chapter was in flight; neither arc starts its second
    # — against the four more the old pool went on to buy.
    assert sorted(provider.prose_chapters) == list(FIRSTS), "only the chapters in flight"
    assert sorted(saved_chapters(path)) == list(FIRSTS), "and every one of them is kept"


def test_a_failing_arc_stops_the_others_too(tmp_path, monkeypatch) -> None:
    """The run is ending either way; the other arcs do not buy the rest of
    themselves first."""
    path = tmp_path / ".work" / "story_state.json"
    stages = Stages(monkeypatch)

    def fail() -> None:
        raise ProviderError("the provider went away")

    provider = Choreographed(stages.stopping, on_first=fail)
    with pytest.raises(ProviderError):
        story(provider, path).run("premise")
    assert len(provider.prose_chapters) == 2, "the other arc stops after its chapter in flight"
    failed = provider.prose_chapters[0]
    assert saved_chapters(path) == [c for c in FIRSTS if c != failed], (
        "the chapter in flight is kept; the failed one is not"
    )


def test_an_uninterrupted_run_writes_every_chapter(tmp_path) -> None:
    path = tmp_path / ".work" / "story_state.json"
    never_stopping = threading.Event()
    never_stopping.set()  # nothing to wait for: each call returns at once
    provider = Choreographed(never_stopping, on_first=lambda: None)
    result = story(provider, path).run("premise")
    assert len(provider.prose_chapters) == 6
    assert len(result.chapters) == 6


def test_a_ctrl_c_while_a_worker_starts_still_waits_for_its_chapter(
    tmp_path, monkeypatch
) -> None:
    """`ThreadPoolExecutor.submit` queues the work, then starts a thread and
    waits for it to begin (`Thread.start` → `_started.wait()`); only then
    does it add the thread to the set `shutdown(wait=True)` joins. A Ctrl-C
    in that wait — observed under a loaded suite — leaves the second arc's
    worker unjoined: it has picked up its arc, passed the stop check, and
    goes on buying its first chapter after `run()` has raised, writing the
    checkpoint behind the caller's back. Reproduced here deterministically
    by a pool that does exactly that to the second worker it starts."""
    path = tmp_path / ".work" / "story_state.json"
    second_began = threading.Event()
    released = threading.Event()
    orphans: list[threading.Thread] = []

    class InterruptedWhileStarting(concurrent.futures.ThreadPoolExecutor):
        def _adjust_thread_count(self):
            known = set(self._threads)
            super()._adjust_thread_count()
            if not known:
                return  # the first arc's worker starts normally
            # The second: started, and the interrupt lands before the pool
            # records it, once its arc's first chapter is under way.
            (started,) = set(self._threads) - known
            self._threads.discard(started)
            concurrent.futures.thread._threads_queues.pop(started, None)
            orphans.append(started)
            assert second_began.wait(PATIENCE_S), "the second arc never began"
            raise KeyboardInterrupt

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", InterruptedWhileStarting)

    class Provider(LockedProvider):
        def complete_json(self, **kw):
            prose = self._classify(kw["system"], kw["schema"]) == "prose"
            if prose and "CHAPTER ch_04:" in kw["user"]:
                second_began.set()
                # A runner that waits for this chapter waits out these five
                # seconds; one that does not has raised by now.
                released.wait(5)
            return super().complete_json(**kw)

    from tests.test_bible import AUDIT_CLEAN, bible_payload

    provider = Provider(
        bible=[bible_payload()],
        originality=[AUDIT_CLEAN],
        outline=[outline_payload(arcs=2, chapters_per_arc=3)],
        chapter_outline=[chapter_plans(3)],
        prose=[prose()],
        ledger=[LEDGER_OK],
        audit=[AUDIT_OK],
    )
    try:
        with pytest.raises(KeyboardInterrupt):
            story(provider, path).run("premise")
        still_buying = [t for t in orphans if t.is_alive()]
        assert not still_buying, "run() raised while a worker was still writing a chapter"
        assert "ch_04" in saved_chapters(path), "and the chapter it was writing is kept"
    finally:
        released.set()
        for thread in orphans:
            thread.join(PATIENCE_S)


def test_an_arc_picked_up_after_a_ctrl_c_buys_nothing(tmp_path, monkeypatch) -> None:
    """The other side of the same hole: the second arc is queued, the Ctrl-C
    lands before any thread is started for it, and the first arc's worker —
    finishing its chapter in flight while the pool shuts down — picks the
    queued arc up. Nothing cancelled it (its future never reached the
    runner), so the worker itself must see the run is ending before it
    buys anything."""
    path = tmp_path / ".work" / "story_state.json"
    first_began = threading.Event()
    interrupted = threading.Event()

    class InterruptedBeforeStarting(concurrent.futures.ThreadPoolExecutor):
        def _adjust_thread_count(self):
            if not self._threads:
                return super()._adjust_thread_count()
            assert first_began.wait(PATIENCE_S), "the first arc never began"
            interrupted.set()
            raise KeyboardInterrupt

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", InterruptedBeforeStarting)

    class Provider(LockedProvider):
        def __init__(self, **kw) -> None:
            super().__init__(**kw)
            self.prose_chapters: list[str] = []

        def complete_json(self, **kw):
            if self._classify(kw["system"], kw["schema"]) == "prose":
                chapter = re.search(r"CHAPTER (ch_\d+):", kw["user"]).group(1)
                self.prose_chapters.append(chapter)
                first_began.set()
                assert interrupted.wait(PATIENCE_S), "the interrupt never came"
            return super().complete_json(**kw)

    from tests.test_bible import AUDIT_CLEAN, bible_payload

    provider = Provider(
        bible=[bible_payload()],
        originality=[AUDIT_CLEAN],
        outline=[outline_payload(arcs=2, chapters_per_arc=3)],
        chapter_outline=[chapter_plans(3)],
        prose=[prose()],
        ledger=[LEDGER_OK],
        audit=[AUDIT_OK],
    )
    with pytest.raises(KeyboardInterrupt):
        story(provider, path).run("premise")
    assert provider.prose_chapters == ["ch_01"], "the queued arc bought nothing"
    assert saved_chapters(path) == ["ch_01"], "the chapter in flight is kept"
