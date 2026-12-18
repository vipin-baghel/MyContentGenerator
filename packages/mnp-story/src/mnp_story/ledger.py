"""Pass 1e — the continuity ledger. PRD section 6.6.

The pipeline's memory. Structured state rather than a prose summary, because
structure is what makes contradiction detection mechanical: "is this character
dead" is a lookup, not a reading-comprehension problem.

Two properties are load-bearing.

**It is extracted from the prose, not from the plan.** A thread may only be
marked closed together with the scene that closes it, so the thread-closure
gate checks what was actually written rather than what was intended. A model
that declares a mystery resolved and never writes the resolution is caught.

**Some of it is computed, not asked for.** Phrase usage is counted here from
the narration, because counting is something code does exactly and a model
does approximately. The ledger then feeds those phrases forward as a ban list,
which is the main defence against a story that reaches for the same
atmospheric line forty times.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.hashing import content_hash
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.script import Chapter
from pydantic import BaseModel, ConfigDict, Field

from mnp_story.audit import Contradiction
from mnp_story.chapters import cast_name
from mnp_story.gates import _words
from mnp_story.generate import generate_validated
from mnp_story.models import (
    MAX_LOOK_DELTA,
    MAX_RECORD_ITEMS,
    MAX_RECORDED_LOOKS,
    MAX_STATE_ITEMS,
    MIN_CUE,
    AppearanceChange,
    CharacterState,
    CharacterUpdate,
    LedgerUpdate,
    Look,
    StoryBible,
    ThreadState,
)
from mnp_story.providers.llm.base import LLMProvider

log = logging.getLogger(__name__)
PROMPT_DIR = Path(__file__).parent / "prompts"

#: Phrases repeated at least this often are fed back as a ban list.
PHRASE_BAN_THRESHOLD = 2
#: Length of the repeated word sequences tracked for that ban list.
PHRASE_NGRAM = 5

#: The continuity block's share of a chapter prompt (PRD 6.5, "<=6,000";
#: `llm.ledger_token_budget`). The whole record is rendered while it fits.
LEDGER_TOKEN_BUDGET = 6000

#: Where a compaction aims the rendered record, as a share of the budget: far
#: enough under it that the chapters after it fit without another (PRD 6.6).
COMPACTION_TARGET = 0.7

#: How many of a character's changes of look a prompt shows, the newest; the
#: older are counted, never dropped from the record (`Ledger.render`).
MAX_LOOKS_SHOWN = 6

#: Past the budget, the share of it the timeline and the used set-pieces may
#: each take: the newest that fit are shown and the rest counted, so neither
#: crowds the established facts out (`Ledger.rendered`). Within the budget
#: both are shown whole, like everything else.
BOUNDED_SHARE = 0.1

#: The lists a character's record carries forward.
_STATE_LISTS = ("injuries", "abilities", "knows")
STATE_LISTS = _STATE_LISTS

_SCENE_ID_RE = re.compile(r"\d{4}[a-z]?")


def thread_key(text: str) -> str:
    """Fold a thread id, label, or question to one comparison key.

    Thread identity used to be whatever the extraction pass happened to
    return: `thread.thread_id or thread.label`. When a model supplied an id for
    one chapter and only a label for the next, the same thread landed under two
    keys — `cost_of_close` open and `The full cost of close killing` closed —
    and the rule that a closed thread never reopens could not see they were the
    same thing. The closure gate then failed a story that had in fact answered
    its question.
    """
    return re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_")[:60]


def normalise_scene_id(text: str) -> str:
    """Pull a bare scene id out of whatever form the model wrote it in.

    The ledger prompt presents scenes as `[0068] narration...`, so a model
    asked which scene closed a thread very reasonably answers `[0068]`. That
    failed an exact match against `0068`, the citation was rejected, and the
    thread was forced back open — three of them in one measured run. Accepting
    the format we ourselves displayed costs nothing and is not a loosening:
    the id still has to exist in the chapter.
    """
    match = _SCENE_ID_RE.search(text or "")
    return match.group(0) if match else (text or "").strip()


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fact: str
    chapter: str


class DigestEntry(BaseModel):
    """One merged line: what it says, and the chapters it draws on.

    The chapters are derived from the lines it replaced (`mnp_story.compaction`),
    never asked for; blank for a list's item, whose chapters the record does
    not keep.
    """

    model_config = ConfigDict(extra="forbid")

    text: str
    first_chapter: str = ""
    last_chapter: str = ""


class Digest(BaseModel):
    """A merged stand-in for the oldest part of the record. PRD 6.6.

    **A derived view, never the record.** The record stays the sum of the
    chapters' updates, every fact and item as extracted; a digest only says
    how the oldest of them are shown to a prompt once the whole no longer
    fits. It is cached in the checkpoint (`StoryState.digests`) under `key`,
    the hash of exactly what it covers — the first `covers` facts, or the
    first `covers` items of one character's list (`facts_key`, `list_key`) —
    so a record whose covered facts are unchanged reuses it, on a resume or
    for a gate rewrite's record, and one whose covered facts a rewrite
    changed no longer matches it and is never shown it.
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["facts", "list"]
    key: str
    covers: int
    #: The character and the list, for a list's digest.
    who: str = ""
    list_name: str = ""
    entries: list[DigestEntry] = Field(default_factory=list)
    #: A list digest's covered items, each hashed (`item_key`), in order: how
    #: it is still matched once the record, at `MAX_RECORD_ITEMS`, has dropped
    #: the oldest of them (`Ledger.list_digest`). Empty in one written before.
    items: list[str] = Field(default_factory=list)


def facts_key(facts: Sequence[Fact]) -> str:
    """The key of a digest standing for exactly these facts, in order."""
    return content_hash({"kind": "facts", "facts": [[f.fact, f.chapter] for f in facts]})


def list_key(who: str, list_name: str, items: Sequence[str]) -> str:
    """The key of a digest standing for exactly these items of one list."""
    return content_hash({"kind": "list", "who": who, "list": list_name, "items": list(items)})


def item_key(item: str) -> str:
    """One list item, hashed: what a list digest records of each item it
    covers (`Digest.items`), to be matched by content, not by position."""
    return content_hash({"item": item})[:16]


def _still_covered(covered: Sequence[str], now: Sequence[str]) -> int:
    """How many of a list's oldest items a digest still covers after the
    record dropped the oldest of what it covered: the most `m` for which the
    list's first `m` items are the digest's last `m` (by `item_key`), with at
    least one dropped — the whole of it is the exact key's case. 0 for none."""
    if not now:
        return 0
    for dropped in range(1, len(covered)):
        m = len(covered) - dropped
        if (
            m <= len(now)
            and covered[dropped] == now[0]
            and list(covered[dropped:]) == list(now[:m])
        ):
            return m
    return 0


@dataclass(frozen=True)
class Entry:
    """One line of the record's "Established" section as a prompt shows it."""

    text: str
    first: str
    last: str
    merged: bool = False


@dataclass(frozen=True)
class Rendered:
    """The record as prompt text, and what the view left out or merged.

    `tokens` is the size of everything the view holds — merged lines in place
    of what they cover, but nothing held back for the budget.
    `compactable_tokens` is the same with the timeline and the used set-pieces
    counted as a view past the budget shows them, at most `BOUNDED_SHARE` of
    it each: compaction merges neither, so that is the size it can bring down,
    and what decides whether it is needed (`compaction.plan_compaction`).
    Measured whole, the two sections of a long story alone kept the record
    over the budget, and a compaction was bought before nearly every chapter
    with nothing left to gain.
    """

    text: str
    tokens: int
    #: None: the same as `tokens` (the record fits, or a caller built it).
    compactable_tokens: int | None = None
    #: Oldest established lines held back to fit the budget.
    hidden_facts: int = 0
    #: The chapters those lines come from.
    hidden_span: tuple[str, str] = ("", "")
    #: List items held back past `MAX_STATE_ITEMS`, by "name's list".
    hidden_items: dict[str, int] = field(default_factory=dict)
    #: Lines shown that are merged summaries.
    merged_facts: int = 0
    #: Oldest used set-pieces held back past the budget (`BOUNDED_SHARE`).
    hidden_set_pieces: int = 0
    #: Oldest timeline entries held back past the budget (`BOUNDED_SHARE`).
    hidden_timeline: int = 0

    @property
    def compactable(self) -> int:
        """`compactable_tokens`, or `tokens` where the two are the same."""
        return self.tokens if self.compactable_tokens is None else self.compactable_tokens

    @property
    def bounded(self) -> bool:
        """Whether anything the record holds is missing from the prompt."""
        return bool(
            self.hidden_facts
            or self.hidden_items
            or self.hidden_set_pieces
            or self.hidden_timeline
        )

    def shortfall(self) -> str:
        """What the prompt does not show, in words; '' when nothing."""
        said = []
        if self.hidden_facts:
            first, last = self.hidden_span
            said.append(
                f"the oldest {self.hidden_facts} established line(s) ({first} to {last})"
            )
        said += [f"the oldest {n} of {where}" for where, n in self.hidden_items.items()]
        if self.hidden_timeline:
            said.append(f"the oldest {self.hidden_timeline} timeline entr(ies)")
        if self.hidden_set_pieces:
            said.append(f"the oldest {self.hidden_set_pieces} used set-piece(s)")
        return "; ".join(said)


class VariantRecord(BaseModel):
    """One later look of a cast member, as the record holds it. PRD 8.3.

    v1 is the blueprint's appearance and is never recorded here; these are
    v2 onwards, in story order, each from an `AppearanceChange` a chapter's
    extraction reported. `variant_id` and `from_chapter` are derived, never
    asked for; `scene_id` is the scene the change was checked against — or
    the chapter's last, when the one cited was not in it. A bundle's
    `Character.variants` and every scene's `character_variants` are computed
    from these (`mnp_story.appearance`).
    """

    model_config = ConfigDict(extra="forbid")

    variant_id: str
    from_chapter: str
    scene_id: str
    appearance: str
    appearance_delta: str = ""
    #: Blank when the change gave none: the look before it keeps its cue.
    identity_cue: str = ""


class Ledger(BaseModel):
    """Everything the story has established so far."""

    model_config = ConfigDict(extra="forbid")

    through_chapter: str = ""
    protagonist_tier: str = ""
    #: Tier as of the end of each chapter, in write order. The escalation gate
    #: reads this series rather than the plan, so a chapter that was supposed
    #: to level the protagonist but never says so on the page shows up as the
    #: flat stretch it is. Kept here because it is continuity state, which
    #: means it survives into `continuity.json` and `validate` can re-check it
    #: offline.
    chapter_tiers: dict[str, str] = Field(default_factory=dict)
    character_states: dict[str, CharacterState] = Field(default_factory=dict)
    established_facts: list[Fact] = Field(default_factory=list)
    threads: dict[str, ThreadState] = Field(default_factory=dict)
    #: Every name a thread has been called, folded, mapped to its key. Held
    #: here rather than on `ThreadState` because `ThreadState` is part of the
    #: prompted schema, and this is bookkeeping the model must never be asked
    #: to supply. Without it, keeping the registry's wording as the display
    #: label discards the paraphrase the extraction pass actually used, and the
    #: next chapter's differently-worded version fails to match.
    thread_aliases: dict[str, str] = Field(default_factory=dict)
    deaths: dict[str, str] = Field(default_factory=dict)
    timeline: list[str] = Field(default_factory=list)
    used_set_pieces: list[str] = Field(default_factory=list)
    phrase_usage: dict[str, int] = Field(default_factory=dict)
    #: Each cast member's later looks, v2 onwards, by cast name (PRD 8.3):
    #: every change, in story order, never folded. Folded from the chapters'
    #: updates like everything else here, so a gate rewrite swaps exactly its
    #: chapter's changes. Which of them a bundle carries is chosen at assembly
    #: (`appearance.select_looks`). Empty in a record written before looks
    #: were extracted, which still loads.
    appearances: dict[str, list[VariantRecord]] = Field(default_factory=dict)

    # -- reads -------------------------------------------------------------

    def is_dead(self, name: str) -> bool:
        return name in self.deaths

    def overused_phrases(self, threshold: int = PHRASE_BAN_THRESHOLD) -> list[str]:
        """Phrases to forbid in the next chapter, most repeated first."""
        return [
            phrase
            for phrase, count in sorted(self.phrase_usage.items(), key=lambda kv: -kv[1])
            if count >= threshold
        ]

    def open_threads(self) -> list[ThreadState]:
        return [t for t in self.threads.values() if t.status == "open"]

    def _thread_aliases(self) -> dict[str, str]:
        """Every name an existing thread can be recognised by, mapped to its key.

        A thread's key and its label are usually different strings — the
        outline registers `cost_of_close` and calls it "The full cost of close
        killing" — so matching an incoming thread against keys alone finds
        nothing when the model supplies only the label. The label and question
        of each entry have to be searchable too.
        """
        aliases: dict[str, str] = {}
        for key, thread in self.threads.items():
            for name in (key, thread.thread_id, thread.label, thread.question):
                if name and name.strip():
                    aliases.setdefault(thread_key(name), key)
        # Names seen in earlier chapters but no longer on the thread, because
        # the registry's wording won the display slot.
        for alias, key in self.thread_aliases.items():
            if key in self.threads:
                aliases.setdefault(alias, key)
        return aliases

    def _remember_aliases(self, thread: ThreadState, key: str) -> None:
        for name in (thread.thread_id, thread.label, thread.question):
            if name and name.strip():
                self.thread_aliases.setdefault(thread_key(name), key)

    def resolve_thread_key(self, thread: ThreadState) -> str:
        """The key an incoming thread belongs under, reusing one if it matches.

        Tried in order of how much the model was asked to commit to: the id it
        was shown, then the label, then the question. The first that matches a
        thread already here — by any of its names — wins, so a thread the
        outline registered keeps its registered id however the extraction pass
        happens to paraphrase it.
        """
        aliases = self._thread_aliases()
        candidates = [
            thread_key(c)
            for c in (thread.thread_id, thread.label, thread.question)
            if c and c.strip()
        ]
        for candidate in candidates:
            if candidate in aliases:
                return aliases[candidate]
        return candidates[0] if candidates else "unnamed_thread"

    # -- writes ------------------------------------------------------------

    def seed_threads(self, registry) -> None:
        """Open every question the outline promised, before chapter one.

        Without this the ledger starts empty, so the extraction pass is shown
        no open questions on the first chapter and invents labels from the
        prose. Those never line up with the registry, and the closure gate then
        reports every registered thread as untouched while the invented
        duplicates sit beside them — eleven threads where the story has four.

        Seeding also improves the prose: chapter one is written against the
        questions the story actually owes the viewer, not against silence.
        """
        for entry in registry:
            key = thread_key(entry.thread_id or entry.label)
            if key in self.threads:
                continue
            self.threads[key] = ThreadState(
                thread_id=key,
                label=entry.label,
                question=entry.question,
                status="open",
            )

    def apply(
        self,
        update: LedgerUpdate,
        chapter: Chapter,
        *,
        tier_ladder: list[str],
        quiet: bool = False,
    ) -> list[str]:
        """Merge one chapter's findings in. Returns the corrections made.

        Corrections rather than failures: an extraction pass getting a detail
        wrong should not stop a seven-hour run, but it must not silently
        corrupt the memory every later chapter is written against either. Each
        rejection is returned and logged — unless `quiet`, for a record being
        rebuilt from updates whose corrections were logged when they were new.
        """
        problems: list[str] = []
        scene_ids = {s.scene_id for s in chapter.scenes}
        index = {t: i for i, t in enumerate(tier_ladder)}
        # Who was dead before this chapter: they cannot change their look in
        # it, but someone who dies in it may have changed before dying.
        dead_before = dict(self.deaths)

        # Tier may never go backwards. The escalation gate reads this series.
        if update.protagonist_tier:
            if tier_ladder and update.protagonist_tier not in index:
                problems.append(
                    f"tier {update.protagonist_tier!r} is not on the ladder; kept "
                    f"{self.protagonist_tier!r}"
                )
            elif self.protagonist_tier and index.get(update.protagonist_tier, 0) < index.get(
                self.protagonist_tier, 0
            ):
                problems.append(
                    f"tier would regress {self.protagonist_tier!r} -> "
                    f"{update.protagonist_tier!r}; kept the higher"
                )
            else:
                self.protagonist_tier = update.protagonist_tier

        for state in update.character_states:
            if self.is_dead(state.name):
                problems.append(
                    f"{state.name} died in {self.deaths[state.name]} but the "
                    "update changes their state; ignored"
                )
                continue
            # A character's tier may not go backwards either (PRD 6.6), where
            # both tiers are rungs of the ladder: `merge_state` takes the newer
            # value, so it used to fall. A tier off the ladder — a rank of
            # another kind — is compared with nothing and taken as it comes.
            prior_state = self.character_states.get(state.name)
            if (
                prior_state is not None
                and state.tier
                and prior_state.tier in index
                and state.tier in index
                and index[state.tier] < index[prior_state.tier]
            ):
                problems.append(
                    f"{state.name}'s tier would regress {prior_state.tier!r} -> "
                    f"{state.tier!r}; kept the higher"
                )
                state = state.model_copy(update={"tier": prior_state.tier})
            # Merged, never replaced: what the chapter did not mention still
            # holds (`merge_state`).
            merged, notes = merge_state(self.character_states.get(state.name), state)
            self.character_states[state.name] = merged
            problems.extend(notes)
            # A state arriving with `alive=False` is a death, and it has to be
            # recorded as one. Death lives in two places — this flag and the
            # `deaths` map — and only the map carries the chapter it happened
            # in. A death known to one and not the other cannot be wound back,
            # so `audit` shows it to every earlier chapter and reports a
            # corpse walking. Keeping the two in step is what makes that
            # rewind possible at all.
            if not merged.alive:
                self.deaths.setdefault(state.name, chapter.chapter_id)

        problems.extend(self._record_looks(update.appearance_changes, chapter, dead_before))

        for name in update.deaths:
            self.deaths.setdefault(name, chapter.chapter_id)
            if name in self.character_states:
                self.character_states[name].alive = False

        self.established_facts.extend(
            Fact(fact=f, chapter=chapter.chapter_id) for f in update.established_facts
        )

        for thread in update.threads:
            key = self.resolve_thread_key(thread)
            existing = self.threads.get(key)

            if thread.status == "closed":
                cited = normalise_scene_id(thread.resolved_by_scene_id)
                if not cited:
                    problems.append(
                        f"thread {key!r} marked closed with no resolving scene; left open"
                    )
                    thread = thread.model_copy(update={"status": "open"})
                elif cited not in scene_ids:
                    problems.append(
                        f"thread {key!r} cites scene "
                        f"{thread.resolved_by_scene_id!r}, which is not in "
                        f"{chapter.chapter_id}; left open"
                    )
                    thread = thread.model_copy(
                        update={"status": "open", "resolved_by_scene_id": ""}
                    )
                else:
                    thread = thread.model_copy(
                        update={
                            "resolved_by_scene_id": cited,
                            "resolved_in_chapter": chapter.chapter_id,
                        }
                    )

            # A thread already closed does not reopen; the prose that closed it
            # still stands.
            if existing and existing.status == "closed" and thread.status == "open":
                continue

            # Keep the registry's wording where there is one. The outline named
            # the question the viewer is owed; the extraction pass paraphrases
            # it differently every chapter, and the prompt reads better with
            # one stable phrasing.
            self._remember_aliases(thread, key)
            self.threads[key] = thread.model_copy(
                update={
                    "thread_id": key,
                    "label": (existing.label if existing else thread.label),
                    "question": thread.question or (existing.question if existing else ""),
                    "last_touched": chapter.chapter_id,
                }
            )

        if update.elapsed:
            self.timeline.append(f"{chapter.chapter_id}: {update.elapsed}")
        for piece in update.set_pieces:
            if piece not in self.used_set_pieces:
                self.used_set_pieces.append(piece)

        self.count_phrases(chapter)
        self.through_chapter = chapter.chapter_id
        # After the tier rules above have had their say, so a rejected
        # regression records the tier the story actually still holds. Recorded
        # only when there is one: an empty string is on no ladder, and the gate
        # reports that as "tier '' is not on the ladder" when what it means is
        # "nobody said". Leaving the key out gets the honest message.
        if self.protagonist_tier:
            self.chapter_tiers[chapter.chapter_id] = self.protagonist_tier

        for problem in problems if not quiet else ():
            log.warning("%s ledger: %s", chapter.chapter_id, problem)
        return problems

    def _record_looks(
        self,
        changes: Sequence[AppearanceChange],
        chapter: Chapter,
        dead: Mapping[str, str],
    ) -> list[str]:
        """Record a chapter's changes of look as new variants. PRD 8.3.

        The scene is checked as a closure's is, and a scene not in the
        chapter is a correction, not a refusal: the prose did change the
        look, so the change is kept from the chapter's last scene — never
        drawn before it happens, and in place from the next chapter on.
        Changes are taken in the order their scenes come, so the ids follow
        the story. The id and the chapter are derived here; nothing about
        them is asked of the model.
        """
        problems: list[str] = []
        if not chapter.scenes:
            return problems
        order = {s.scene_id: i for i, s in enumerate(chapter.scenes)}
        last = chapter.scenes[-1].scene_id
        placed: list[tuple[int, AppearanceChange, str]] = []
        for change in changes:
            if change.name in dead:
                problems.append(
                    f"{change.name} died in {dead[change.name]} but the update "
                    "changes their look; ignored"
                )
                continue
            cited = normalise_scene_id(change.scene_id)
            if cited not in order:
                problems.append(
                    f"{change.name}'s change of look cites scene "
                    f"{change.scene_id!r}, which is not in {chapter.chapter_id}; "
                    f"recorded from its last scene, {last}"
                )
                cited = last
            placed.append((order[cited], change, cited))
        placed.sort(key=lambda entry: entry[0])
        for _, change, scene_id in placed:
            problems.extend(self._add_look(change, chapter.chapter_id, scene_id))
        return problems

    def _add_look(self, change: AppearanceChange, chapter_id: str, scene_id: str) -> list[str]:
        """One more look for `change.name`: a new variant, whatever came before.

        Every change is kept, with the id of its place — the character's
        first change v2, the next v3 — and never folded into another: which
        looks a bundle carries is decided at assembly, where the part's
        chapters are known (`appearance.select_looks`). A look folded into an
        earlier one used to keep that one's start, and every scene from there
        on was drawn in a transformation that had not happened yet.

        Only the id space bounds it: past `MAX_RECORDED_LOOKS` (`v99`, the
        last id the contract accepts) the change is not recorded, and a
        capacity notice says so; later scenes stay in an earlier look.
        """
        looks = self.appearances.setdefault(change.name, [])
        if len(looks) >= MAX_RECORDED_LOOKS:
            return [
                look_ids_notice(
                    change.name, chapter_id, change.appearance_delta, looks[-1].variant_id
                )
            ]
        cue = change.identity_cue.strip()
        if len(cue) < MIN_CUE:
            cue = looks[-1].identity_cue if looks else ""
        looks.append(
            VariantRecord(
                variant_id=f"v{len(looks) + 2}",
                from_chapter=chapter_id,
                scene_id=scene_id,
                appearance=change.appearance,
                appearance_delta=change.appearance_delta.strip(),
                identity_cue=cue,
            )
        )
        return []

    def count_phrases(self, chapter: Chapter) -> None:
        """Track repeated word sequences. Counted here, never asked for.

        Counting is something code does exactly. Asking a model how often it
        repeated itself gets an approximation, and this number decides what the
        next chapter is forbidden from writing.
        """
        counter: Counter[str] = Counter()
        for scene in chapter.scenes:
            tokens = _words(scene.narration)
            for i in range(len(tokens) - PHRASE_NGRAM + 1):
                counter[" ".join(tokens[i : i + PHRASE_NGRAM])] += 1
        for phrase, count in counter.items():
            self.phrase_usage[phrase] = self.phrase_usage.get(phrase, 0) + count

    # -- prompt rendering --------------------------------------------------

    def render(
        self,
        *,
        token_budget: int = LEDGER_TOKEN_BUDGET,
        digests: Mapping[str, Digest] | None = None,
    ) -> str:
        """The record as prompt text: every fact, while it fits the budget.

        This is what every chapter is written against and every audit checks,
        so a fact left out of it is a fact the story has forgotten. It used to
        show the newest 25 whatever the size: a measured ten-chapter record
        held 76 facts, about 4,200 tokens in full against a budget of 6,000,
        and the prompt carried 1,800 of them. Chapter nine re-snuffed two
        streets that went dark in chapter three, and chapter ten's audit said
        the record "only mentions a single" lantern where four facts said four.

        `digests` are the merged views compaction has made (PRD 6.6,
        `mnp_story.compaction`): one whose key matches the oldest facts, or
        the oldest items of a character's list, is shown in their place,
        marked as merged. Above the budget even so, the newest lines that fit
        are shown, the prompt says how many are held back, and a warning is
        logged — the fallback when nothing compacted them; the timeline and
        the used set-pieces are then held to `BOUNDED_SHARE` of the budget
        each, the newest that fit, the rest counted. Nothing is ever deleted
        from the record.
        """
        return self.rendered(token_budget=token_budget, digests=digests).text

    def rendered(
        self,
        *,
        token_budget: int = LEDGER_TOKEN_BUDGET,
        digests: Mapping[str, Digest] | None = None,
        quiet: bool = False,
    ) -> Rendered:
        """`render`, with what the view merged and held back. `quiet` logs
        nothing, for a caller that only measures."""
        if not self.through_chapter:
            return Rendered(text="", tokens=0)
        digests = digests or {}
        # As written while that fits: a digest stands in for facts only when
        # they do not, so a gate rewrite of an early chapter, whose record
        # fits, is shown that record whole even though a digest of it exists.
        entries = [Entry(f.fact, f.chapter, f.chapter) for f in self.established_facts]
        hidden_items: dict[str, int] = {}
        text = self._render(entries, digests=digests, hidden_items=hidden_items)
        if _approx_tokens(text) > token_budget:
            compacted = self.fact_entries(digests)
            if any(e.merged for e in compacted):
                entries, hidden_items = compacted, {}
                text = self._render(entries, digests=digests, hidden_items=hidden_items)
        merged = sum(1 for e in entries if e.merged)
        tokens = _approx_tokens(text)
        if tokens <= token_budget:
            self._warn_items(hidden_items, quiet)
            return Rendered(
                text=text, tokens=tokens, hidden_items=hidden_items, merged_facts=merged
            )

        # The timeline and the used set-pieces, shown whole above, are held to
        # a share of the budget each here: the newest that fit, the rest counted.
        share = int(token_budget * 4 * BOUNDED_SHARE)
        timeline_shown = _newest_that_fit([f"- {t}" for t in self.timeline], share, 1)
        pieces_shown = _newest_that_fit(self.used_set_pieces, share, 2)
        bounds = {"timeline_shown": timeline_shown, "pieces_shown": pieces_shown}
        # Every line as written, the two sections bounded: what compaction,
        # which merges facts and lists only, can bring down.
        compactable = _approx_tokens(
            self._render(entries, digests=digests, hidden_items={}, **bounds)
        )
        room = token_budget * 4 - len(
            self._render([], hidden=len(entries), held=entries, digests=digests, **bounds)
        )
        shown: list[Entry] = []
        for entry in reversed(entries):
            room -= len(_entry_line(entry)) + 1  # the newline
            if room < 0:
                break
            shown.append(entry)
        shown.reverse()
        hidden = len(entries) - len(shown)
        held = entries[:hidden]
        if not quiet and hidden:
            log.warning(
                "ledger through %s is ~%d tokens, over the %d-token prompt budget: "
                "chapters and audits see the newest %d of %d established lines. "
                "Nothing is deleted; no compaction covers the rest (PRD 6.6)",
                self.through_chapter,
                tokens,
                token_budget,
                len(shown),
                len(entries),
            )
        self._warn_items(hidden_items, quiet)
        return Rendered(
            text=self._render(shown, hidden=hidden, held=held, digests=digests, **bounds),
            tokens=tokens,
            compactable_tokens=compactable,
            hidden_facts=hidden,
            hidden_span=(held[0].first, held[-1].last) if held else ("", ""),
            hidden_items=hidden_items,
            merged_facts=sum(1 for e in shown if e.merged),
            hidden_set_pieces=len(self.used_set_pieces) - pieces_shown,
            hidden_timeline=len(self.timeline) - timeline_shown,
        )

    def _warn_items(self, hidden: Mapping[str, int], quiet: bool) -> None:
        if quiet:
            return
        for where, n in hidden.items():
            log.warning(
                "ledger through %s: the oldest %d of %s are over the %d a prompt "
                "shows, and no compaction covers them; kept on the record, not "
                "shown (PRD 6.6)",
                self.through_chapter,
                n,
                where,
                MAX_STATE_ITEMS,
            )

    def facts_digest(self, digests: Mapping[str, Digest]) -> Digest | None:
        """The digest standing for the most of the oldest facts, if any does.

        Checked by key against the facts as they are now, so a digest of
        facts a rewrite has since changed is never shown.
        """
        best: Digest | None = None
        for digest in digests.values():
            if digest.kind != "facts" or not 0 < digest.covers <= len(self.established_facts):
                continue
            if best is not None and digest.covers <= best.covers:
                continue
            if facts_key(self.established_facts[: digest.covers]) == digest.key:
                best = digest
        return best

    @staticmethod
    def list_digest(
        who: str, list_name: str, items: Sequence[str], digests: Mapping[str, Digest]
    ) -> Digest | None:
        """The digest standing for the most of one list's oldest items, if any.

        By its key while the list still starts with exactly what it covers.
        And once the list holds `MAX_RECORD_ITEMS`, whose fold drops the
        oldest item at every addition, by the content of what it covers
        (`Digest.items`): the part of it the list still holds, returned as a
        digest covering that many. Matched by key alone, a list at the bound
        matched no digest again, and a paid compaction re-merged some 224
        items before every chapter from then on.
        """
        best: Digest | None = None
        hashed: list[str] | None = None
        for digest in digests.values():
            if digest.kind != "list" or digest.who != who or digest.list_name != list_name:
                continue
            covers = 0
            if 0 < digest.covers <= len(items) and (
                list_key(who, list_name, items[: digest.covers]) == digest.key
            ):
                covers = digest.covers
            elif digest.items and len(items) >= MAX_RECORD_ITEMS:
                hashed = hashed if hashed is not None else [item_key(i) for i in items]
                covers = _still_covered(digest.items, hashed)
            if not covers or (best is not None and covers <= best.covers):
                continue
            best = (
                digest
                if covers == digest.covers
                else digest.model_copy(update={"covers": covers})
            )
        return best

    def fact_entries(self, digests: Mapping[str, Digest] | None = None) -> list[Entry]:
        """The established lines a prompt shows: merged ones, then the rest."""
        digest = self.facts_digest(digests or {})
        entries: list[Entry] = []
        rest = self.established_facts
        if digest is not None:
            entries += [
                Entry(e.text, e.first_chapter, e.last_chapter, merged=True)
                for e in digest.entries
            ]
            rest = self.established_facts[digest.covers :]
        entries += [Entry(f.fact, f.chapter, f.chapter) for f in rest]
        return entries

    def list_view(
        self, state: CharacterState, list_name: str, digests: Mapping[str, Digest] | None = None
    ) -> tuple[list[DigestEntry], list[str], int]:
        """One list as a prompt shows it: merged items, the items shown as
        written, and how many older ones are held back past `MAX_STATE_ITEMS`.
        As written while it holds no more than that."""
        items = list(getattr(state, list_name))
        if len(items) <= MAX_STATE_ITEMS:
            return [], items, 0
        digest = self.list_digest(state.name, list_name, items, digests or {})
        merged = list(digest.entries) if digest is not None else []
        raw = items[digest.covers :] if digest is not None else items
        room = max(MAX_STATE_ITEMS - len(merged), MAX_STATE_ITEMS // 2)
        hidden = max(0, len(raw) - room)
        return merged, raw[hidden:], hidden

    def _render(
        self,
        entries: Sequence[Entry],
        *,
        hidden: int = 0,
        held: Sequence[Entry] = (),
        digests: Mapping[str, Digest] | None = None,
        hidden_items: dict[str, int] | None = None,
        whole: bool = False,
        timeline_shown: int | None = None,
        pieces_shown: int | None = None,
    ) -> str:
        """The record as text. `timeline_shown` and `pieces_shown` are how
        many of the newest timeline entries and used set-pieces to show; None
        for all of them, which every render within the budget shows."""
        lines = [f"Through {self.through_chapter}. Protagonist tier: {self.protagonist_tier}."]
        lists_merged = False

        if self.character_states:
            lines.append("\nCharacters:")
            for state in self.character_states.values():
                bits = [f"tier {state.tier}" if state.tier else "", state.location]
                for list_name, label in (
                    ("injuries", "injured"),
                    ("abilities", "can"),
                    ("knows", "knows"),
                ):
                    if not getattr(state, list_name) or not state.alive:
                        continue
                    if whole:
                        merged, raw, gone = [], list(getattr(state, list_name)), 0
                    else:
                        merged, raw, gone = self.list_view(state, list_name, digests)
                    shown: list[str] = []
                    if merged:
                        lists_merged = True
                        shown.append(
                            "[earlier, merged: " + "; ".join(e.text for e in merged) + "]"
                        )
                    if gone:
                        shown.append(f"[{gone} earlier not shown]")
                        if hidden_items is not None:
                            hidden_items[f"{state.name}'s {list_name}"] = gone
                    bits.append(f"{label}: " + ", ".join([*shown, *raw]))
                status = "DEAD" if not state.alive else ", ".join(b for b in bits if b)
                lines.append(f"- {state.name}: {status}")
            if lists_merged:
                # Said, as a merged fact is: the audit must read a summary as
                # one, and a list-only compaction is the kind a live run makes.
                lines.append(
                    "(An [earlier, merged: ...] entry stands for several of that "
                    "list's earlier items, summarised. A detail it leaves out may "
                    "still be recorded.)"
                )

        # So the audit can hold a chapter to them: a scar a later chapter
        # forgets is a contradiction, and an image drawn with it regardless.
        # Each character's newest `MAX_LOOKS_SHOWN`, the rest counted: the
        # record keeps every change, and a transformation told a step a
        # chapter would otherwise grow this block without bound. Bounded in
        # the whole render too (`approx_tokens`), since compaction merges no
        # look and so could never shrink what it measured.
        changed = {name: looks for name, looks in self.appearances.items() if looks}
        if changed:
            lines.append("\nLooks changed for good (drawn this way from then on):")
            for name, looks in changed.items():
                gone = max(0, len(looks) - MAX_LOOKS_SHOWN)
                shown = [f"[{gone} earlier not shown]"] if gone else []
                shown += [
                    f"{look.appearance_delta or 'a new look'} ({look.from_chapter})"
                    for look in looks[gone:]
                ]
                lines.append(f"- {name}: " + "; ".join(shown))

        if self.deaths:
            lines.append(
                "\nDead (may not appear or act): "
                + ", ".join(f"{n} ({c})" for n, c in self.deaths.items())
            )

        # Elapsed story time, a chapter at a time (PRD 6.6): folded into the
        # record from every update and once shown to no prompt, so no chapter
        # or audit could hold the story's clock to what had passed.
        if self.timeline:
            keep = len(self.timeline) if timeline_shown is None else timeline_shown
            gone = len(self.timeline) - keep
            lines.append("\nTime elapsed, by chapter:")
            if gone:
                lines.append(f"({gone} earlier entries not shown)")
            lines.extend(f"- {t}" for t in self.timeline[gone:])

        if entries or hidden:
            lines.append("\nEstablished:")
        if hidden:
            # Said in the prompt, not only the log: an audit that believes it
            # sees the whole record reports what it cannot see as absent.
            first = held[0].first if held else ""
            last = held[-1].last if held else ""
            lines.append(
                f"({hidden} earlier facts, {first} to {last}, "
                "are not shown: the record has outgrown its prompt budget. "
                "Something missing here may still be established.)"
            )
        if any(e.merged for e in entries):
            # Said, so the audit reads a summary as one: it stands for several
            # facts, and a detail it leaves out is not thereby contradicted.
            lines.append(
                "(Lines marked [merged ...] each stand for several earlier facts, "
                "summarised, from the chapters named. A detail they leave out may "
                "still be established.)"
            )
        lines.extend(_entry_line(e) for e in entries)

        open_threads = self.open_threads()
        if open_threads:
            lines.append("\nStill unanswered:")
            lines.extend(f"- {t.question or t.label}" for t in open_threads)

        # Every one while the record fits; it used to be the newest twelve
        # whatever the size, so a set-piece from early on could be repeated.
        if self.used_set_pieces:
            keep = len(self.used_set_pieces) if pieces_shown is None else pieces_shown
            gone = len(self.used_set_pieces) - keep
            shown_pieces = ([f"[{gone} earlier not shown]"] if gone else []) + list(
                self.used_set_pieces[gone:]
            )
            lines.append("\nAlready used (do not repeat): " + "; ".join(shown_pieces))

        return "\n".join(lines)

    def approx_tokens(self) -> int:
        """The whole record's size as prompt text, whatever `render` shows.

        Measured on the full render, not the shown one — every fact, every
        list item, every timeline entry and every used set-piece as written,
        nothing merged or held back. It used to measure
        `render()`, which was already capped at 25 facts, so the budget check
        built on it could never fire. The looks are the exception: every
        render shows each character's newest `MAX_LOOKS_SHOWN`, and so does
        this, since no compaction could shrink the rest.
        """
        if not self.through_chapter:
            return 0
        whole = [Entry(f.fact, f.chapter, f.chapter) for f in self.established_facts]
        return _approx_tokens(self._render(whole, whole=True))


def _entry_line(entry: Entry) -> str:
    """One established line as the prompt shows it; a merged one says so."""
    if not entry.merged:
        return f"- {entry.text}"
    span = (
        entry.first
        if entry.first == entry.last or not entry.last
        else f"{entry.first}-{entry.last}"
    )
    return f"- [merged {span}] {entry.text}"


def _newest_that_fit(items: Sequence[str], room: int, separator: int) -> int:
    """How many of the newest `items` fit in `room` characters, each followed
    by a `separator` of that many characters. All of them when all fit."""
    shown = 0
    for item in reversed(items):
        room -= len(item) + separator
        if room < 0:
            break
        shown += 1
    return shown


def _approx_tokens(text: str) -> int:
    return len(text) // 4


def _fold_item(text: str) -> str:
    """One comparison key for a state item, however it was spaced or cased."""
    return " ".join(text.casefold().split()).strip(" .;,")


#: What marks `merge_state`'s capacity notice among a fold's problems.
_CAPACITY_MARK = " the record holds; dropped the oldest "
#: What marks `Ledger._add_look`'s notice that a character's looks ran out of
#: ids (`MAX_RECORDED_LOOKS`), and the change was not recorded.
_LOOK_IDS_MARK = (
    " later looks a variant id can name, so it is not recorded; later scenes stay in "
)

#: The notice an earlier build's `_add_look` gave when it folded a change of
#: look past the contract's four into the last look. Nothing writes it now;
#: kept only so a checkpoint that build wrote can have it taken out of its
#: chapter warnings once the looks are refolded (`StoryRunner._refold_looks`).
LEGACY_LOOK_FOLD_MARK = " looks a bundle holds, so it is folded into "


def is_capacity_notice(problem: str) -> bool:
    """Whether a fold problem only says the record ran out of room.

    Either the record dropped its oldest items, or a character's looks ran
    out of ids (`MAX_RECORDED_LOOKS`) and the newest was not recorded. It is
    a notice, not a correction: nothing the chapter said was refused. And its
    text quotes what was dropped, so it changes whenever an earlier chapter's
    does. `runner._rejection` compared it as a correction, so every gate
    rewrite of a chapter before the cap was reached was discarded as a later
    chapter "no longer fitting" — measured on a live run, where a rewrite
    that fixed the one soft failure was paid for and thrown away.
    """
    return _CAPACITY_MARK in problem or _LOOK_IDS_MARK in problem


def join_deltas(deltas: Sequence[str]) -> str:
    """Several changes of look said as one: each non-blank delta, oldest
    first, joined and cut to the contract's bound (`MAX_LOOK_DELTA`) with an
    ellipsis. For a look a bundle carries after skipping the ones before it
    (`appearance.select_looks`): its delta then says every change since the
    look before it that the bundle carries."""
    joined = "; ".join(d.strip() for d in deltas if d and d.strip())
    if len(joined) > MAX_LOOK_DELTA:
        joined = joined[: MAX_LOOK_DELTA - 1].rsplit(" ", 1)[0].rstrip(" ;,") + "…"
    return joined


def look_ids_notice(name: str, chapter_id: str, delta: str, last: str) -> str:
    """The capacity notice for a change of look past `MAX_RECORDED_LOOKS`,
    which is not recorded: `last` is the character's last recorded look,
    the one later scenes stay in. One wording for both write paths
    (`Ledger._add_look`, `merge_looks`), so a story written in parallel
    warns exactly as the same story written a chapter at a time."""
    return (
        f"{name}: a change of look in {chapter_id} ({delta.strip() or 'unnamed'}) is past "
        f"the {MAX_RECORDED_LOOKS}{_LOOK_IDS_MARK}{last}"
    )


def merge_looks(
    earlier: Mapping[str, list[VariantRecord]],
    later: Mapping[str, list[VariantRecord]],
    *,
    notices: list[tuple[str, str]] | None = None,
) -> dict[str, list[VariantRecord]]:
    """Two records' looks as one, `later`'s after `earlier`'s. PRD 8.3, 6.9.

    For per-arc records written in parallel, merged in arc order — which is
    story order, so each character's looks are simply laid end to end and
    their ids derived again from their place: an arc written alone numbers
    its first change v2 whatever an earlier arc did. Nothing is folded, as
    `Ledger._add_look` folds nothing, so the ids are the ones the sequential
    path gives the same changes; only past `MAX_RECORDED_LOOKS` are the
    newest left out, as there — and, given `notices`, each one left out adds
    `(chapter_id, notice)` with `_add_look`'s own wording (`look_ids_notice`),
    since no arc written alone reached the cap to say so.
    """
    merged = {name: list(looks) for name, looks in earlier.items()}
    for name, looks in later.items():
        laid: list[VariantRecord] = []
        every = [*merged.get(name, []), *looks]
        for look in every[:MAX_RECORDED_LOOKS]:
            # A change that named no cue keeps the look before it's, as
            # `_add_look` does: in its own arc that was the blueprint's.
            cue = look.identity_cue or (laid[-1].identity_cue if laid else "")
            laid.append(
                look.model_copy(update={"variant_id": f"v{len(laid) + 2}", "identity_cue": cue})
            )
        if notices is not None:
            notices.extend(
                (
                    look.from_chapter,
                    look_ids_notice(
                        name, look.from_chapter, look.appearance_delta, laid[-1].variant_id
                    ),
                )
                for look in every[MAX_RECORDED_LOOKS:]
            )
        merged[name] = laid
    return merged


def current_looks(bible: StoryBible, ledger: Ledger) -> dict[str, Look]:
    """Each cast member's look as the record stands, by cast name.

    The blueprint's appearance and cue until the record holds a change of
    look, then the latest one — its cue, or the one before it when the
    change gave none. What the chapter prose is shown, so its narration and
    image prompts follow the look production will draw, and what extraction
    is shown, so a change it reports starts from the right look.
    """
    looks: dict[str, Look] = {}
    for character in bible.characters:
        recorded = ledger.appearances.get(character.name) or []
        if not recorded:
            looks[character.name] = Look(character.appearance, character.identity_cue)
            continue
        latest = recorded[-1]
        looks[character.name] = Look(
            appearance=latest.appearance,
            identity_cue=latest.identity_cue or character.identity_cue,
            variant_id=latest.variant_id,
            since=latest.from_chapter,
            delta=latest.appearance_delta,
        )
    return looks


def merge_state(
    prior: CharacterState | None, change: CharacterState
) -> tuple[CharacterState, list[str]]:
    """One character's record after a chapter: the old carried forward, then changed.

    `change` is normally a `CharacterUpdate` — what extraction says the
    chapter added and, under `no_longer`, what it took away. Anything else
    already recorded stays. Replacing the state instead let each chapter's
    extraction redefine it from what that chapter happened to mention: a
    measured protagonist reached chapter ten without the dead fingers, locked
    knee and loose molar of chapters one to five, all of them permanent.

    `change` may also be another record (`runner._merge_ledgers` joins
    per-arc records this way); it has no `no_longer`, so nothing is cleared.
    A dead character stays dead, and scalars take the newer value when it is
    not blank.

    Nothing goes at `MAX_STATE_ITEMS`, the forty a prompt shows: past that the
    oldest are shown merged (`mnp_story.compaction`) or held back from the
    prompt, never removed from the record. They used to be removed here, and
    a measured protagonist's forty-first `knows` item cost the first. Past
    `MAX_RECORD_ITEMS`, the fallback bound on the record itself, the oldest
    go, reported — a capacity notice (`is_capacity_notice`) — rather than
    failing a paid call or a reload of the record.
    """
    problems: list[str] = []
    who = change.name
    clearing = list(getattr(change, "no_longer", []))
    cleared = {_fold_item(t) for t in clearing}
    matched: set[str] = set()
    lists: dict[str, list[str]] = {}
    for name in _STATE_LISTS:
        kept: list[str] = []
        for item in getattr(prior, name) if prior else []:
            if _fold_item(item) in cleared:
                matched.add(_fold_item(item))
            else:
                kept.append(item)
        seen = {_fold_item(i) for i in kept}
        for item in getattr(change, name):
            if _fold_item(item) and _fold_item(item) not in seen:
                kept.append(item)
                seen.add(_fold_item(item))
        if len(kept) > MAX_RECORD_ITEMS:
            dropped, kept = kept[:-MAX_RECORD_ITEMS], kept[-MAX_RECORD_ITEMS:]
            problems.append(
                f"{who}: {name} passed the {MAX_RECORD_ITEMS}{_CAPACITY_MARK}{dropped}"
            )
        lists[name] = kept
    for item in clearing:
        if _fold_item(item) not in matched:
            problems.append(
                f"{who}: no_longer {item!r} matches nothing recorded; nothing cleared"
            )
    merged = CharacterState(
        name=who,
        alive=change.alive and (prior.alive if prior else True),
        tier=change.tier or (prior.tier if prior else ""),
        location=change.location or (prior.location if prior else ""),
        **lists,
    )
    return merged, problems


def _recorded_states(ledger: Ledger) -> str:
    """The living cast's record, one item per line so it can be quoted back.

    Extraction used to be shown none of it. Asked for "any injury that
    persists" with no record of the injuries so far, it returned the ones this
    chapter's prose happened to mention, and a replace-on-write merge deleted
    the rest.

    The newest `MAX_STATE_ITEMS` of each list, as written, so a `no_longer`
    can quote one exactly — never a merged summary, which matches nothing
    recorded. The record keeps the older ones (`merge_state`); the count of
    them is said, so their absence here is not read as their loss.
    """
    blocks: list[str] = []
    for state in ledger.character_states.values():
        if not state.alive:
            continue
        lines = [state.name + (f" — last seen: {state.location}" if state.location else "")]
        for list_name, label in (
            ("injuries", "injury"),
            ("abilities", "can"),
            ("knows", "knows"),
        ):
            items = getattr(state, list_name)
            older = max(0, len(items) - MAX_STATE_ITEMS)
            if older:
                lines.append(f"  ({older} older {list_name} are recorded and carry forward)")
            lines += [f"  {label}: {item}" for item in items[older:]]
        blocks.append("\n".join(lines))
    return "\n".join(blocks) or "- nothing recorded yet"


def extract_ledger_update(
    chapter: Chapter,
    bible: StoryBible,
    ledger: Ledger,
    *,
    provider: LLMProvider,
    model: str,
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
    disputed: Sequence[Contradiction] = (),
) -> LedgerUpdate:
    """Read a written chapter and say what it established.

    `disputed` are the audit's unresolved major findings on this chapter. A
    chapter accepted with them used to be extracted like a clean one, so the
    claim the audit rejected was recorded as an established fact and every
    later chapter was audited against the error.
    """
    system = (PROMPT_DIR / "ledger_system.md").read_text(encoding="utf-8")
    prose = "\n\n".join(f"[{s.scene_id}] {s.narration}" for s in chapter.scenes)
    open_threads = (
        "\n".join(f"- {t.label}: {t.question or ''}" for t in ledger.open_threads())
        or "- none yet"
    )
    rules = "\n".join(f"- {r}" for r in bible.world.rules) or "- none stated"
    looks = (
        "\n".join(
            f"- {name}: {look.appearance}"
            for name, look in current_looks(bible, ledger).items()
            if not ledger.is_dead(name)
        )
        or "- nobody"
    )
    rejected = ""
    if disputed:
        rejected = (
            "REJECTED BY THE CONTINUITY AUDIT\n"
            "These claims in this chapter contradict the world rules or the "
            "record and were not fixed. They are errors in the prose, not facts. "
            "Do not record them, or anything restating them, as established "
            "facts, character knowledge or abilities.\n"
            + "\n".join(f"- {c}" for c in disputed)
            + "\n\n"
        )
    user = f"""\
LADDER
{" < ".join(bible.power_system.tiers)}

TIER BEFORE THIS CHAPTER
{ledger.protagonist_tier or "none recorded yet"}

CAST
{", ".join(c.name for c in bible.characters)}

RECORDED STATE
Carried forward on its own. Report only what this chapter changes.
{_recorded_states(ledger)}

CURRENT LOOKS
How each living cast member looks going into this chapter. A permanent change
of look you record starts from this and keeps everything it does not change.
{looks}

WORLD RULES
Already known. Do not re-record them, and never record a restatement that
differs from one.
{rules}

OPEN QUESTIONS SO FAR
{open_threads}

{rejected}CHAPTER {chapter.chapter_id}: {chapter.title}

{prose}

Extract what this chapter established.
"""
    update, _ = generate_validated(
        LedgerUpdate,
        provider=provider,
        model=model,
        system=system,
        user=user,
        stage="ledger",
        costs=costs,
        retry=retry,
        what=f"{chapter.chapter_id} ledger",
    )
    return update


#: How far an extracted tier may sit from the planned one before the plan is
#: preferred. One rung covers the honest case — prose that shows the climb a
#: chapter early or late. More than that is a misread.
MAX_TIER_DRIFT = 1


def _agreed_tier(extracted: str, planned: str, ladder: list[str], chapter_id: str) -> str:
    """Reconcile what the prose said with what the plan intended.

    Extraction carries this signal badly. In a measured run it read chapter
    one as `Borrowed Hands` — the fifth of seven rungs — when the plan said
    `Clean Kill`, the first. The ledger's own "never regress" rule then
    rejected every later, correct reading as a regression, so the whole
    five-chapter series recorded a single pinned tier and the escalation gate
    failed a story whose plan climbed cleanly.

    The plan is not automatically right, and deferring to it entirely would
    make the gate check the plan against itself. So the prose wins whenever it
    is plausible, and only an implausible jump defers to the plan.
    """
    extracted, planned = extracted.strip(), planned.strip()
    if not extracted:
        if planned:
            log.info("%s: no tier in the prose; using the planned %s", chapter_id, planned)
        return planned
    if not planned or not ladder:
        return extracted

    index = {tier: i for i, tier in enumerate(ladder)}
    if extracted not in index or planned not in index:
        return extracted

    drift = abs(index[extracted] - index[planned])
    if drift > MAX_TIER_DRIFT:
        log.warning(
            "%s: prose reads as tier %r but the plan says %r, %d rungs apart; using the plan",
            chapter_id,
            extracted,
            planned,
            drift,
        )
        return planned
    return extracted


def update_ledger(
    ledger: Ledger,
    chapter: Chapter,
    bible: StoryBible,
    *,
    provider: LLMProvider,
    model: str,
    planned_tier: str = "",
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
    disputed: Sequence[Contradiction] = (),
    planned_before: str = "",
) -> list[str]:
    """Extract and merge. Returns corrections made during the merge.

    `planned_tier` is the chapter outline's `tier_at_chapter`. Narration rarely
    names a tier out loud — a measured chapter mentioned none at all — so
    extraction returns it blank, and a blank series makes the escalation gate
    fail for the wrong reason. The plan already decided this value, so the
    extraction confirms or corrects it rather than inventing it.

    `planned_before` is the previous chapter's planned tier. Extraction is
    told to report the tier held before the chapter when none is stated, so
    a crossing an earlier chapter missed would be echoed through every
    chapter after it. A chapter whose plan does not cross was told it is at
    the planned tier throughout, so there the echo is the record lagging,
    not the prose, and the plan is recorded.

    `disputed` are the audit's unresolved majors. An unresolved contradiction
    is not a fact: a measured run recorded one — "the one thing the guild
    could never forgive", said of an act a world rule permits — and the next
    two chapters were audited against it, one rewrite paid for prose that
    matched the rule. Extraction is shown the claims, and a fact that still
    shares a phrase with one is dropped here and reported.
    """
    update, dropped = reconcile_update(
        ledger,
        chapter,
        bible,
        provider=provider,
        model=model,
        planned_tier=planned_tier,
        costs=costs,
        retry=retry,
        disputed=disputed,
        planned_before=planned_before,
    )
    problems = fold_update(ledger, update, chapter, tier_ladder=bible.power_system.tiers)
    return [*dropped, *problems]


def reconcile_update(
    ledger: Ledger,
    chapter: Chapter,
    bible: StoryBible,
    *,
    provider: LLMProvider,
    model: str,
    planned_tier: str = "",
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
    disputed: Sequence[Contradiction] = (),
    planned_before: str = "",
) -> tuple[LedgerUpdate, list[str]]:
    """The paid half of `update_ledger`: extract, then settle it with the plan.

    Returns the update exactly as it is to be folded in, and the facts it
    dropped. Kept apart from the fold because the update is worth keeping:
    a record rebuilt from each chapter's update is the only way to swap one
    chapter's contribution for another's without disturbing the chapters
    after it (`fold_update`).
    """
    update = extract_ledger_update(
        chapter,
        bible,
        ledger,
        provider=provider,
        model=model,
        costs=costs,
        retry=retry,
        disputed=disputed,
    )
    # Keyed by the blueprint's spelling, because the record is merged by name
    # and a short form would start a second record beside the first. A short
    # form two cast members share is settled by who is on this chapter's
    # page — except for a death, which only the whole cast may settle: filed
    # under the wrong person, it bars them from every chapter after it.
    present = {cid for scene in chapter.scenes for cid in scene.characters_in_scene}
    on_page = [c.name for c in bible.characters if c.character_id in present]
    update = update.model_copy(
        update={
            "character_states": [
                s.model_copy(
                    update={"name": cast_name(s.name, bible, among=on_page if s.alive else ())}
                )
                for s in update.character_states
            ],
            "deaths": [cast_name(n, bible) for n in update.deaths],
        }
    )
    dropped: list[str] = []
    # A change of look is a new reference portrait, and only the cast has
    # one: a change reported for anyone else has nothing to redraw. Settled
    # here, where the cast is known, so the update kept for the next rebuild
    # holds only what the fold may record.
    cast = {c.name for c in bible.characters}
    looks: list[AppearanceChange] = []
    for change in update.appearance_changes:
        name = cast_name(change.name, bible, among=on_page)
        if name not in cast:
            dropped.append(
                f"dropped a change of look for {change.name!r}, who is not in the "
                "cast: only a cast member has a reference portrait to redraw"
            )
            continue
        looks.append(change.model_copy(update={"name": name}))
    update = update.model_copy(update={"appearance_changes": looks})
    if disputed:
        # Matched on `claim` only. `conflicts_with` quotes the rule, and a
        # correct restatement of the rule is exactly the fact worth keeping.
        claims = [(c, _ngrams(c.claim)) for c in disputed]
        kept: list[str] = []
        for fact in update.established_facts:
            grams = _ngrams(fact)
            hit = next((c for c, g in claims if grams & g), None)
            if hit is None:
                kept.append(fact)
                continue
            dropped.append(
                f"dropped fact {fact!r}: restates unresolved contradiction [{hit.scene_id}]"
            )
        update = update.model_copy(update={"established_facts": kept})
    for problem in dropped:
        log.warning("%s ledger: %s", chapter.chapter_id, problem)
    extracted = update.protagonist_tier
    if _is_lagging_echo(
        extracted,
        ledger.protagonist_tier,
        planned_tier,
        planned_before,
        bible.power_system.tiers,
    ):
        log.info(
            "%s: extraction repeats the record's %s, below the planned %s, on a "
            "chapter that does not cross; recording the plan",
            chapter.chapter_id,
            extracted,
            planned_tier,
        )
        extracted = planned_tier
    update = update.model_copy(
        update={
            "protagonist_tier": _agreed_tier(
                extracted,
                planned_tier,
                bible.power_system.tiers,
                chapter.chapter_id,
            )
        }
    )
    return update, dropped


def fold_update(
    ledger: Ledger,
    update: LedgerUpdate,
    chapter: Chapter,
    *,
    tier_ladder: list[str],
    quiet: bool = False,
) -> list[str]:
    """The free half: merge a settled update into the record.

    Deterministic, so folding the same updates over the same chapters always
    rebuilds the same record. The update is copied first, so nothing `apply`
    does to the record can reach back into an update kept for the next rebuild.

    Nothing is pruned (PRD 6.6). This used to call a `compact` that deleted
    all but twenty facts once the record passed its token budget — measured
    on a render already capped at 25 facts, so it never fired, and would have
    destroyed the record when it did. The budget is `render`'s concern now.
    """
    return ledger.apply(
        update.model_copy(deep=True), chapter, tier_ladder=tier_ladder, quiet=quiet
    )


def _is_lagging_echo(
    extracted: str, held: str, planned: str, planned_before: str, ladder: list[str]
) -> bool:
    """Whether an extracted tier is only the record's stale value repeated.

    True when the plan holds its tier through this chapter and the record is
    already below it. A chapter whose plan does cross is left alone: there a
    reading that did not move is a missed crossing, and the runner repairs it.
    """
    index = {tier: i for i, tier in enumerate(ladder)}
    extracted, held = extracted.strip(), held.strip()
    if not extracted or extracted != held or planned != planned_before:
        return False
    if held not in index or planned not in index:
        return False
    return index[held] < index[planned]


def _ngrams(text: str, n: int = PHRASE_NGRAM) -> set[str]:
    """Every run of `n` words, folded the way phrase counting folds them."""
    tokens = _words(text)
    return {" ".join(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


__all__ = [
    "COMPACTION_TARGET",
    "LEDGER_TOKEN_BUDGET",
    "LEGACY_LOOK_FOLD_MARK",
    "MAX_LOOKS_SHOWN",
    "STATE_LISTS",
    "Digest",
    "DigestEntry",
    "Entry",
    "Fact",
    "Ledger",
    "Rendered",
    "VariantRecord",
    "current_looks",
    "extract_ledger_update",
    "facts_key",
    "fold_update",
    "is_capacity_notice",
    "join_deltas",
    "list_key",
    "look_ids_notice",
    "merge_looks",
    "merge_state",
    "reconcile_update",
    "update_ledger",
]


#: Re-exported so callers do not need to reach into `models` for these.
CharacterState = CharacterState
CharacterUpdate = CharacterUpdate
ThreadState = ThreadState
ThreadStatus = Literal["open", "closed"]
