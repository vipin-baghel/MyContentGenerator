"""Compaction — the oldest of the record, merged to fit its prompt. PRD 6.6.

Every chapter is written against the whole continuity record and every audit
checks it, while it fits `LEDGER_TOKEN_BUDGET`. A live ten-chapter run passed
that budget by chapter nine, and its protagonist's `knows` passed the forty
items a prompt shows by chapter eight; from then on the prompt carried only
the newest lines, so a three-hour story would write its last third without
its first third's facts. This pass merges and generalises the oldest lines
instead — who, what, where and which rule kept, the wording condensed — so a
prompt carries the substance of all of them. Three properties hold it up.

**It is a view, never the record.** The record stays the sum of the chapters'
updates (`StoryState.chapter_updates`), every fact as extracted. A compaction
makes `Digest`s, cached in the checkpoint under the hash of exactly the facts
or items each covers; `Ledger.render` shows a digest in place of what it
covers only while those are unchanged. A gate rewrite that changes a covered
fact therefore invalidates it, and the next prompt compacts again or falls
back to the newest lines that fit — never to a summary of prose that no
longer exists.

**Nothing is dropped.** Each merged line names the numbered lines it
replaces, and a reply that leaves any line out of every merged line is sent
back for repair (`generate_validated`). The chapters a merged fact draws on
are derived from those numbers, never asked for.

**Some of the record is never merged**: a character's tier, whether they are
alive and where they are, the open threads, the deaths, the protagonist's
tier, the looks and the phrase counts. Those are the lines whose loss makes a
visible contradiction, and they are small. Only the established facts, and a
character's lists past the forty a prompt shows, are merged.

The caller (`StoryRunner._record_text`) decides whether the call may be made
— the ceiling, one compaction per chapter boundary — books it (stage
`compaction`, through `call_counted`), and reports it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.retry import RetryConfig
from pydantic import BaseModel, ConfigDict, Field

from mnp_story.generate import generate_validated
from mnp_story.ledger import (
    COMPACTION_TARGET,
    LEDGER_TOKEN_BUDGET,
    STATE_LISTS,
    Digest,
    DigestEntry,
    Fact,
    Ledger,
    facts_key,
    item_key,
    list_key,
)
from mnp_story.models import ASKED, MAX_CAST, MAX_STATE_ITEMS
from mnp_story.providers.llm.base import LLMProvider

PROMPT_DIR = Path(__file__).parent / "prompts"

#: The share of their size merged facts are assumed to keep, when choosing how
#: many to merge to bring the record down to `COMPACTION_TARGET`. They are
#: asked for at under a third of the count and forty words each; 0.45 is the
#: cautious end of that, so a compaction errs towards merging more.
MERGED_SHARE = 0.45
#: How many merged facts are asked for, per line merged.
MERGED_COUNT_SHARE = 0.3
#: The newest chapters whose facts always stay as written: what the next
#: chapter picks up from is never a summary.
KEEP_CHAPTERS = 1
#: Fewer new facts than this are not worth a call.
MIN_FACTS = 4
#: The most merged facts one pass asks for, stated in the schema.
FACTS_ASKED = 40
#: Earlier merged facts are merged again only once they take more than this
#: share of the budget; until then they are kept as they are and only newer
#: facts are merged, so the oldest are not condensed afresh every time.
PRIOR_SHARE = 0.3
#: A list past `MAX_STATE_ITEMS` keeps its newest items as written...
LIST_KEEP = 16
#: ...and merges the older ones into at most this many.
LIST_ITEMS_ASKED = 8


# -- the prompted shape ---------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class MergedFact(_Strict):
    text: str = Field(
        max_length=600,
        description=(
            "One durable fact standing for the lines it replaces: who, what, where "
            "and which rule, with the names and numbers kept, in at most 40 words."
        ),
    )
    replaces: list[int] = Field(
        max_length=100,
        description=(
            "The numbers of the lines it replaces, as the list gives them — "
            "usually two to eight. Every numbered line belongs to some merged fact."
        ),
    )


class MergedItem(_Strict):
    text: str = Field(
        max_length=400,
        description="One item standing for the ones it replaces, in at most 25 words.",
    )
    replaces: list[int] = Field(
        max_length=60,
        description=(
            "The numbers of the items it replaces — usually two to six. Every "
            "numbered item belongs to some merged item."
        ),
    )


class MergedList(_Strict):
    name: str = Field(
        max_length=120, description="The character, spelled as the heading gives it."
    )
    list_name: Literal["injuries", "abilities", "knows"] = Field(
        description="Which of their lists, as the heading gives it."
    )
    items: list[MergedItem] = Field(
        default_factory=list,
        max_length=30,
        description="The merged items, oldest first; at most 8.",
        json_schema_extra=ASKED,
    )


class CompactedRecord(_Strict):
    """What one compaction returns: merged facts, and merged list items.

    Shape only (CLAUDE.md, "Ask a model for shape, not for constraints"):
    how many to return is stated in the descriptions and the prompt, and that
    every line is kept is checked in code (`_problems`) and repaired.
    """

    facts: list[MergedFact] = Field(
        default_factory=list,
        max_length=80,
        description=(
            "The merged facts, in story order; at most 40, and fewer than the "
            "lines they replace. Empty when no facts were given to merge."
        ),
        json_schema_extra=ASKED,
    )
    lists: list[MergedList] = Field(
        default_factory=list,
        max_length=MAX_CAST * len(STATE_LISTS),
        description="One entry for each character's list you were asked to merge.",
        json_schema_extra=ASKED,
    )


# -- what to merge ----------------------------------------------------------------


@dataclass(frozen=True)
class Source:
    """One numbered line a compaction is shown."""

    text: str
    first: str = ""
    last: str = ""
    #: Already a merged line, from an earlier compaction.
    merged: bool = False


@dataclass(frozen=True)
class FactsJob:
    #: How many of the oldest facts the new digest stands for.
    covers: int
    key: str
    #: Earlier merged lines kept as they are, ahead of the new ones.
    kept: tuple[DigestEntry, ...]
    sources: tuple[Source, ...]
    asked: int


@dataclass(frozen=True)
class ListJob:
    who: str
    list_name: str
    covers: int
    key: str
    sources: tuple[Source, ...]
    asked: int
    #: The covered items, each hashed (`ledger.item_key`), for the digest:
    #: how it is matched once the record drops the oldest of them.
    items: tuple[str, ...] = ()


@dataclass(frozen=True)
class CompactionPlan:
    """What one compaction pass would merge, and why it is needed."""

    through: str
    #: The record's size as the prompt would show it now, and the budget.
    tokens: int
    budget: int
    facts: FactsJob | None
    lists: tuple[ListJob, ...]

    @property
    def lines(self) -> int:
        return len(self.facts.sources) if self.facts else 0

    @property
    def items(self) -> int:
        return sum(len(job.sources) for job in self.lists)


@dataclass(frozen=True)
class Compacted:
    """A compaction's digests, and what it merged into what."""

    digests: tuple[Digest, ...]
    facts_merged: int
    facts_into: int
    items_merged: int
    items_into: int


def plan_compaction(
    ledger: Ledger,
    digests: Mapping[str, Digest],
    *,
    budget: int = LEDGER_TOKEN_BUDGET,
) -> CompactionPlan | None:
    """What a compaction of `ledger` would merge, or None when nothing overflows.

    It overflows when the render, with the digests already made, is past its
    token budget, or when a living character's list shows more than the
    `MAX_STATE_ITEMS` a prompt holds. Facts are merged from the oldest until
    the record should come back under `COMPACTION_TARGET` of the budget —
    never the newest chapter's — and a list keeps its newest `LIST_KEEP`
    items as written and merges the rest.

    The render is measured as `Rendered.compactable`: the timeline and the
    used set-pieces, which no compaction merges, counted at the share of the
    budget a prompt past it shows of them. Counted whole, they alone kept a
    long story over the budget, and a compaction — merging ever more facts to
    make room they kept taking — was bought before nearly every chapter.
    """
    if not ledger.through_chapter:
        return None
    lists = tuple(_list_jobs(ledger, digests))
    now = ledger.rendered(token_budget=budget, digests=digests, quiet=True)
    size = now.compactable
    facts = _facts_job(ledger, digests, size, budget) if size > budget else None
    if facts is None and not lists:
        return None
    return CompactionPlan(
        through=ledger.through_chapter,
        tokens=now.tokens,
        budget=budget,
        facts=facts,
        lists=lists,
    )


def _list_jobs(ledger: Ledger, digests: Mapping[str, Digest]):
    for state in ledger.character_states.values():
        # A dead character is shown as DEAD and nothing else.
        if not state.alive:
            continue
        for list_name in STATE_LISTS:
            items = list(getattr(state, list_name))
            digest = Ledger.list_digest(state.name, list_name, items, digests)
            merged = list(digest.entries) if digest is not None else []
            start = digest.covers if digest is not None else 0
            if len(merged) + len(items) - start <= MAX_STATE_ITEMS:
                continue
            covers = len(items) - LIST_KEEP
            sources = [Source(e.text, merged=True) for e in merged]
            sources += [Source(item) for item in items[start:covers]]
            if covers <= start or len(sources) < 2:
                continue
            yield ListJob(
                who=state.name,
                list_name=list_name,
                covers=covers,
                key=list_key(state.name, list_name, items[:covers]),
                sources=tuple(sources),
                asked=min(LIST_ITEMS_ASKED, len(sources) - 1),
                items=tuple(item_key(item) for item in items[:covers]),
            )


def _facts_job(
    ledger: Ledger, digests: Mapping[str, Digest], tokens: int, budget: int
) -> FactsJob | None:
    facts = ledger.established_facts
    digest = ledger.facts_digest(digests)
    start = digest.covers if digest is not None else 0
    prior = list(digest.entries) if digest is not None else []
    limit = _recent_start(facts, KEEP_CHAPTERS)
    need = (tokens - int(budget * COMPACTION_TARGET)) / (1 - MERGED_SHARE)
    covers, taken = start, 0.0
    while covers < limit and taken < need:
        taken += (len(facts[covers].fact) + 3) / 4
        covers += 1
    if covers - start < MIN_FACTS:
        return None
    new = [Source(f.fact, f.chapter, f.chapter) for f in facts[start:covers]]
    prior_tokens = sum(len(e.text) + 24 for e in prior) / 4
    remerge = prior_tokens > budget * PRIOR_SHARE
    sources = [
        *(
            Source(e.text, e.first_chapter, e.last_chapter, merged=True)
            for e in prior
            if remerge
        ),
        *new,
    ]
    asked = max(1, min(FACTS_ASKED, math.ceil(len(sources) * MERGED_COUNT_SHARE)))
    return FactsJob(
        covers=covers,
        key=facts_key(facts[:covers]),
        kept=() if remerge else tuple(prior),
        sources=tuple(sources),
        asked=asked,
    )


def _recent_start(facts: Sequence[Fact], chapters: int) -> int:
    """Where the facts of the newest `chapters` chapters begin."""
    seen: list[str] = []
    for i in range(len(facts) - 1, -1, -1):
        if facts[i].chapter not in seen:
            if len(seen) == chapters:
                return i + 1
            seen.append(facts[i].chapter)
    return 0


# -- the pass ------------------------------------------------------------------------


def compact(
    plan: CompactionPlan,
    *,
    provider: LLMProvider,
    model: str,
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
) -> Compacted:
    """Merge what `plan` says, and return the digests to show in its place.

    One call through the generate-validate-repair loop, booked under
    `compaction`. Raises what that loop raises; the caller falls back to the
    bounded view.
    """
    system = (PROMPT_DIR / "compaction_system.md").read_text(encoding="utf-8")
    result, _ = generate_validated(
        CompactedRecord,
        provider=provider,
        model=model,
        system=system,
        user=_prompt(plan),
        stage="compaction",
        costs=costs,
        retry=retry,
        validate=lambda parsed: _problems(parsed, plan),
        what=f"record through {plan.through} compaction",
    )
    return _digests(result, plan)


def _prompt(plan: CompactionPlan) -> str:
    blocks = [
        f"THE RECORD THROUGH {plan.through}\n"
        f"It has outgrown what a chapter prompt holds (about {plan.tokens:,} tokens "
        f"against {plan.budget:,}). Merge its oldest lines as asked below; the "
        "newer ones, and everything not listed here, stay as they are."
    ]
    if plan.facts is not None:
        job = plan.facts
        lines = [
            f"{n}. [{_span(s.first, s.last)}]{' (merged before)' if s.merged else ''} {s.text}"
            for n, s in enumerate(job.sources, start=1)
        ]
        blocks.append(
            f"FACTS TO MERGE — the oldest {len(job.sources)}, in story order\n"
            + "\n".join(lines)
            + f"\n\nMerge these into at most {job.asked} facts, under `facts`."
        )
    else:
        blocks.append("FACTS TO MERGE\nNone this time: leave `facts` empty.")
    if plan.lists:
        parts = []
        for job in plan.lists:
            items = "\n".join(
                f"{n}. {s.text}{' (merged before)' if s.merged else ''}"
                for n, s in enumerate(job.sources, start=1)
            )
            parts.append(
                f"{job.who} — {job.list_name}: the oldest {len(job.sources)}, into at "
                f"most {job.asked}\n{items}"
            )
        blocks.append(
            "LISTS TO MERGE — one entry under `lists` for each, numbered on its own\n"
            + "\n\n".join(parts)
        )
    else:
        blocks.append("LISTS TO MERGE\nNone this time: leave `lists` empty.")
    blocks.append(
        "Every numbered line must be in the `replaces` of at least one merged line. Merge now."
    )
    return "\n\n".join(blocks)


def _span(first: str, last: str) -> str:
    if not last or first == last:
        return first or "?"
    return f"{first}-{last}"


def _fold(text: str) -> str:
    return " ".join(text.casefold().split())


def _entry_for(result: CompactedRecord, job: ListJob) -> MergedList | None:
    return next(
        (
            entry
            for entry in result.lists
            if _fold(entry.name) == _fold(job.who) and entry.list_name == job.list_name
        ),
        None,
    )


def _problems(result: CompactedRecord, plan: CompactionPlan) -> list[str]:
    """Why a reply does not merge what was asked, as repair instructions.

    Every numbered line must be kept inside some merged line: a compaction
    that loses a fact is worse than none, because the prompt then shows a
    summary that looks complete. A reply that merges nothing is no
    compaction either.
    """
    problems: list[str] = []
    if plan.facts is not None:
        problems += _coverage(
            "facts",
            [(m.text, m.replaces) for m in result.facts],
            len(plan.facts.sources),
            plan.facts.asked,
        )
    for job in plan.lists:
        entry = _entry_for(result, job)
        where = f"lists: {job.who}'s {job.list_name}"
        if entry is None:
            problems.append(
                f"{where}: no entry; give one merging its {len(job.sources)} numbered items"
            )
            continue
        problems += _coverage(
            where, [(i.text, i.replaces) for i in entry.items], len(job.sources), job.asked
        )
    return problems


def _coverage(
    what: str, merged: Sequence[tuple[str, Sequence[int]]], n: int, asked: int
) -> list[str]:
    if not merged:
        return [f"{what}: nothing returned; merge the {n} numbered lines into at most {asked}"]
    problems: list[str] = []
    if any(not text for text, _ in merged):
        problems.append(f"{what}: a merged line is empty; every merged line says something")
    cited = {r for _, group in merged for r in group}
    stray = sorted(r for r in cited if not 1 <= r <= n)
    if stray:
        problems.append(f"{what}: {stray} are not line numbers here; the lines run 1 to {n}")
    missing = sorted(set(range(1, n + 1)) - cited)
    if missing:
        problems.append(
            f"{what}: line(s) {_ranges(missing)} are in no merged line's `replaces`. "
            "Every line must be kept, inside some merged line"
        )
    if len(merged) >= n:
        problems.append(
            f"{what}: {len(merged)} merged lines for {n} is no merge; give at most {asked}"
        )
    return problems


def _ranges(numbers: Sequence[int]) -> str:
    """`1-3, 7` for [1, 2, 3, 7]."""
    spans: list[list[int]] = []
    for n in numbers:
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)


def _digests(result: CompactedRecord, plan: CompactionPlan) -> Compacted:
    digests: list[Digest] = []
    facts_into = items_into = 0
    if plan.facts is not None:
        job = plan.facts
        n = len(job.sources)
        placed = []
        for merged in result.facts:
            numbers = sorted(r for r in merged.replaces if 1 <= r <= n)
            if not numbers:
                continue
            # The sources run in story order, so the lowest number it replaces
            # holds its earliest chapter and the highest its latest.
            first, last = job.sources[numbers[0] - 1], job.sources[numbers[-1] - 1]
            placed.append(
                (
                    numbers[0],
                    DigestEntry(
                        text=merged.text,
                        first_chapter=first.first,
                        last_chapter=last.last or last.first,
                    ),
                )
            )
        placed.sort(key=lambda pair: pair[0])
        facts_into = len(placed)
        digests.append(
            Digest(
                kind="facts",
                key=job.key,
                covers=job.covers,
                entries=[*job.kept, *(entry for _, entry in placed)],
            )
        )
    for job in plan.lists:
        entry = _entry_for(result, job)
        if entry is None:
            continue
        n = len(job.sources)
        items = sorted(
            (i for i in entry.items if any(1 <= r <= n for r in i.replaces)),
            key=lambda i: min(r for r in i.replaces if 1 <= r <= n),
        )
        items_into += len(items)
        digests.append(
            Digest(
                kind="list",
                key=job.key,
                covers=job.covers,
                who=job.who,
                list_name=job.list_name,
                entries=[DigestEntry(text=i.text) for i in items],
                items=list(job.items),
            )
        )
    return Compacted(
        digests=tuple(digests),
        facts_merged=plan.lines,
        facts_into=facts_into,
        items_merged=plan.items,
        items_into=items_into,
    )


__all__ = [
    "FACTS_ASKED",
    "LIST_ITEMS_ASKED",
    "LIST_KEEP",
    "Compacted",
    "CompactedRecord",
    "CompactionPlan",
    "MergedFact",
    "MergedItem",
    "MergedList",
    "compact",
    "plan_compaction",
]
