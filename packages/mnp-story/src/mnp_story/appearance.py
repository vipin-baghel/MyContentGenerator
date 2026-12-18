"""Appearance variants in the contract. PRD 8.3.

A long story's cast does not look the same at the end as at the start: a
protagonist takes a scar, loses an eye, trades a jacket for a coat. The record
holds every later look of each cast member (`Ledger.appearances`), introduced
by the ledger from the prose; this module turns them into what a bundle
carries:

* which looks it carries — at most `MAX_VARIANTS` per character, the
  contract's bound, chosen here for the bundle's own chapters
  (`select_looks`);
* `Character.variants` — those looks, the blueprint's appearance as v1 from
  the story's first chapter (`contract_cast`);
* every scene's `character_variants` — for each character in the scene, the
  latest carried look begun by that scene (`variant_maps`).

All of it is computed here, at bundle assembly, and never asked of a model:
which look a scene shows follows from where the scene sits and where each
change happened, which code knows exactly and a model could only guess — and
a guess that picks a look before its chapter is a script the contract
refuses. No scene is ever drawn in a look that begins after it: a character
who changes more often than a bundle can carry is drawn *behind* the story
where a look was not carried, never ahead of it.

`validate` recomputes none of it — a hand edit that picks another look for a
scene is legal while the contract accepts it — and only reports what
production would have to guess at (`variant_notes`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from mnp_core.models.script import Chapter, Character, Script, Variant

from mnp_story.ledger import Ledger, VariantRecord, join_deltas
from mnp_story.models import MAX_VARIANTS, StoryBible

#: Where the blueprint's look begins: the story's first chapter. A story's
#: chapters are numbered from one across every part (`ChapterOutline
#: .finalise`), so a later part's bundle carries v1 from a chapter it does not
#: hold, as it carries any look an earlier part introduced; the contract asks
#: only that no scene uses a look before its chapter.
FIRST_CHAPTER = "ch_01"

#: How a bundle's looks for one character were decided (`LookSelection.rule`),
#: in the order they are tried.
#: The blueprint's and every look begun by the bundle's last chapter fit.
CARRY_ALL = "all"
#: Only the looks in force during the bundle fit: the one in force at its
#: first scene and every one begun inside it. Nothing is drawn behind.
CARRY_SPAN = "span"
#: The character is in no scene of the bundle: only the latest look begun by
#: its end is carried, the one an added scene would draw.
CARRY_ABSENT = "absent"
#: Chosen to draw the character as little behind the story as possible.
CARRY_SELECTED = "selected"

#: Where a look begins: `(chapter number, scene position)`, with -1 before a
#: chapter's first scene and infinity after its last.
Position = tuple[int, float]


def _number(chapter_id: str) -> int:
    """Story order for `ch_NN`: numeric, so `ch_10` follows `ch_09`."""
    digits = re.sub(r"\D", "", chapter_id)
    return int(digits) if digits else 0


@dataclass(frozen=True)
class _Look:
    """One of a character's looks as a bundle sees it: its place in the
    story (0 for the blueprint's v1) and where it begins among the bundle's
    scenes."""

    index: int
    variant_id: str
    begins: Position
    record: VariantRecord | None = None


@dataclass(frozen=True)
class LookSelection:
    """Which of one character's looks a bundle carries, and what that costs.

    `recorded` are the ids of every look begun by the bundle's last chapter,
    v1 first; `carried` the ones the bundle carries, in story order, and the
    only ones any scene of it draws. `scenes` counts the scenes of the bundle
    the character is in; `behind` those drawn in an older look than the one
    the story has reached, `most_behind` by how many changes at most, and
    `changes_behind` the sum over them.
    """

    character_id: str
    name: str
    rule: str
    recorded: tuple[str, ...]
    carried: tuple[str, ...]
    variants: tuple[Variant, ...]
    scenes: int = 0
    behind: int = 0
    most_behind: int = 0
    changes_behind: int = 0
    #: Each carried look with where it begins, for `drawn_at`.
    _begins: tuple[tuple[Position, str], ...] = ()

    @property
    def dropped(self) -> tuple[str, ...]:
        """Recorded looks this bundle does not carry."""
        return tuple(v for v in self.recorded if v not in self.carried)

    def drawn_at(self, position: Position) -> str | None:
        """The look a scene at `position` draws: the latest carried look that
        has begun by it."""
        begun = [vid for at, vid in self._begins if at <= position]
        return begun[-1] if begun else None

    def report(self) -> dict:
        """As `quality_report.json`'s `looks` and generate's `run.finish`
        (`looks_carried`) record it."""
        return {
            "character_id": self.character_id,
            "name": self.name,
            "rule": self.rule,
            "recorded": len(self.recorded),
            "carried": list(self.carried),
            "dropped": list(self.dropped),
            "scenes": self.scenes,
            "behind": self.behind,
            "most_behind": self.most_behind,
            "changes_behind": self.changes_behind,
        }


def _positions(chapters: Sequence[Chapter]) -> tuple[dict[str, Position], set[int]]:
    where: dict[str, Position] = {}
    held: set[int] = set()
    for chapter in chapters:
        number = _number(chapter.chapter_id)
        held.add(number)
        for position, scene in enumerate(chapter.scenes):
            where[scene.scene_id] = (number, position)
    return where, held


def _begins(look: VariantRecord, where: dict[str, Position], held: set[int]) -> Position:
    """Where a recorded look begins among the bundle's scenes.

    At its scene when that scene is here, in the look's chapter. A look whose
    scene is not here is placed by its chapter alone: from the chapter's end
    when the chapter is here (its scene gone, say), which never draws a
    change before it happens; before every scene of later chapters when it is
    not (an earlier part's). So no scene can select a look before its
    `from_chapter`, which the contract refuses.
    """
    number = _number(look.from_chapter)
    begins = where.get(look.scene_id)
    if begins is None or begins[0] != number:
        return (number, math.inf) if number in held else (number, -1)
    return begins


def _in_force(timeline: Sequence[_Look], position: Position) -> int:
    """The index, in `timeline`, of the look the story has reached at
    `position`: the last in story order that has begun."""
    found = 0
    for i, look in enumerate(timeline):
        if look.begins <= position:
            found = i
    return found


#: One carried look's share of the objective, and one run of looks drawn in
#: it: `(Σ w·lag², Σ w·lag, scenes behind, looks carried, -Σ 2^index)`.
_Cost = tuple[int, int, int, int, int]


def _add(*costs: _Cost) -> _Cost:
    return tuple(sum(parts) for parts in zip(*costs, strict=True))  # type: ignore[return-value]


def _choose(indices: Sequence[int], weights: Sequence[int], cap: int) -> list[int]:
    """The positions in `indices` (record order, the first always carried)
    that a bundle carries, at most `cap`, by an exact dynamic programme.

    Minimised, in this order: the scenes drawn behind weighted by the square
    of how many changes behind (so no stretch lags far to save short lags
    elsewhere), then by how many, then how many scenes lag at all, then how
    many looks are carried (a sheet set nobody draws is wasted production),
    then the later looks are preferred — `-Σ 2^index` compares sets as their
    largest members do, so no two choices ever tie. Every term adds up over
    runs of looks drawn in one carried look, which is what makes the
    programme exact. `weights[u]` is how many of the character's scenes the
    story shows in look `indices[u]`; a look carried draws itself and every
    uncarried one after it, until the next carried one.
    """
    n = len(indices)
    w0, w1, w2 = [0], [0], [0]
    for u, w in enumerate(weights):
        w0.append(w0[-1] + w)
        w1.append(w1[-1] + w * u)
        w2.append(w2[-1] + w * u * u)

    def run(a: int, b: int) -> _Cost:
        """Looks `a` to `b - 1` drawn in look `a`."""
        n0, n1, n2 = w0[b] - w0[a], w1[b] - w1[a], w2[b] - w2[a]
        return (n2 - 2 * a * n1 + a * a * n0, n1 - a * n0, n0 - weights[a], 0, 0)

    def carry(t: int) -> _Cost:
        return (0, 0, 0, 1, -(1 << indices[t]))

    # best[k][b]: the cheapest `k` carried looks ending with look `b`, every
    # look before `b` drawn; with the look before `b` to walk back through.
    best: list[dict[int, tuple[_Cost, int | None]]] = [{} for _ in range(cap + 1)]
    best[1][0] = (carry(0), None)
    for k in range(2, cap + 1):
        for b in range(1, n):
            options = [
                (_add(cost, run(a, b), carry(b)), a)
                for a, (cost, _) in best[k - 1].items()
                if a < b
            ]
            if options:
                best[k][b] = min(options)
    final = min(
        (_add(cost, run(a, n)), k, a)
        for k in range(1, cap + 1)
        for a, (cost, _) in best[k].items()
    )
    _, k, at = final
    chosen: list[int] = []
    while at is not None:
        chosen.append(at)
        at = best[k][at][1]
        k -= 1
    return sorted(chosen)


def _variant(
    look: _Look, character, previous: _Look | None, timeline: Sequence[_Look]
) -> Variant:
    """A carried look as the contract carries it. Its delta says every change
    since the carried look before it: its own when nothing was skipped."""
    if look.record is None:
        return Variant(
            variant_id="v1", from_chapter=FIRST_CHAPTER, appearance=character.appearance
        )
    record = look.record
    delta: str | None = record.appearance_delta or None
    if previous is not None and look.index - previous.index > 1:
        delta = (
            join_deltas(
                [
                    t.record.appearance_delta
                    for t in timeline[previous.index + 1 : look.index + 1]
                    if t.record is not None
                ]
            )
            or None
        )
    return Variant(
        variant_id=record.variant_id,
        from_chapter=record.from_chapter,
        appearance=record.appearance,
        appearance_delta=delta,
        identity_cue=record.identity_cue or None,
    )


def select_looks(
    chapters: Sequence[Chapter], bible: StoryBible, record: Ledger | None = None
) -> dict[str, LookSelection]:
    """Which looks a bundle of `chapters` carries, per character id. PRD 8.3.

    At most `MAX_VARIANTS` per character (read when called), tried in order:

    * **all** — the blueprint's v1 and every look begun by the bundle's last
      chapter fit, and are all carried (so a bundle whose cast changes little
      is exactly what it always was);
    * **span** — the looks in force during the bundle fit: the one in force
      at its first scene, and every one begun inside it. Nothing is drawn
      behind;
    * **absent** — the character is in no scene of the bundle: only the
      latest look begun by its end, the one a scene added by hand would draw;
    * **selected** — the look in force at the bundle's first scene and the
      rest chosen to draw the character as little behind the story as
      possible (`_choose`), counted over the scenes of this bundle they are
      in.

    Each scene then draws the latest carried look begun by it, so none is
    ever drawn ahead of the story. The choice depends only on `chapters` and
    the record's looks up to their end, so a part's never changes once the
    parts after it are written. Positions are `variant_maps`'s.
    """
    cap = MAX_VARIANTS
    where, held = _positions(chapters)
    scenes = [(number, position) for number, position in where.values()]
    first: Position | None = None
    end: Position = (math.inf, math.inf)  # type: ignore[assignment]
    if chapters and any(c.scenes for c in chapters):
        first = min(scenes)
        end = (max(held), math.inf)
    appears: dict[str, list[Position]] = {}
    for chapter in chapters:
        number = _number(chapter.chapter_id)
        for position, scene in enumerate(chapter.scenes):
            for cid in dict.fromkeys(scene.characters_in_scene):
                appears.setdefault(cid, []).append((number, position))

    looks_of = record.appearances if record is not None else {}
    chosen: dict[str, LookSelection] = {}
    for character in bible.characters:
        timeline = [_Look(0, "v1", (-1, -1))]
        for i, look in enumerate(looks_of.get(character.name) or [], start=1):
            timeline.append(_Look(i, look.variant_id, _begins(look, where, held), look))
        begun = [t for t in timeline if t.begins <= end]
        mine = appears.get(character.character_id, [])

        if len(begun) <= cap:
            rule, carried = CARRY_ALL, begun
        else:
            start = timeline[_in_force(timeline, first)].index if first is not None else 0
            span = [t for t in begun if t.index >= start]
            if len(span) <= cap:
                rule, carried = CARRY_SPAN, span
            elif not mine:
                rule, carried = CARRY_ABSENT, [begun[-1]]
            else:
                weights = [0] * len(span)
                slot = {t.index: u for u, t in enumerate(span)}
                for position in mine:
                    weights[slot[timeline[_in_force(timeline, position)].index]] += 1
                rule = CARRY_SELECTED
                carried = [span[u] for u in _choose([t.index for t in span], weights, cap)]

        behind = most = total = 0
        order = [(t.begins, t.variant_id) for t in carried]
        rank = {t.variant_id: t.index for t in timeline}
        for position in mine:
            drawn = [vid for at, vid in order if at <= position]
            if not drawn:
                continue
            lag = timeline[_in_force(timeline, position)].index - rank[drawn[-1]]
            if lag > 0:
                behind, total, most = behind + 1, total + lag, max(most, lag)
        variants = tuple(
            _variant(t, character, carried[i - 1] if i else None, timeline)
            for i, t in enumerate(carried)
        )
        chosen[character.character_id] = LookSelection(
            character_id=character.character_id,
            name=character.name,
            rule=rule,
            recorded=tuple(t.variant_id for t in begun),
            carried=tuple(t.variant_id for t in carried),
            variants=variants,
            scenes=len(mine),
            behind=behind,
            most_behind=most,
            changes_behind=total,
            _begins=tuple(order),
        )
    return chosen


def contract_cast(
    bible: StoryBible,
    record: Ledger | None = None,
    chapters: Sequence[Chapter] = (),
    *,
    selection: dict[str, LookSelection] | None = None,
) -> list[Character]:
    """The contract's cast: every blueprint character with the looks the
    bundle of `chapters` carries (`select_looks`).

    v1 is the blueprint's appearance, from the first chapter; each carried
    later look follows with the id and chapter the ledger derived for it. A
    look's cue is carried only when the change named one: the contract then
    falls back to the character's own (`Character.cue_at`). With no chapters
    every recorded look counts as begun, and a character with more than the
    contract holds carries the latest.
    """
    selection = selection if selection is not None else select_looks(chapters, bible, record)
    return [
        Character(
            character_id=character.character_id,
            name=character.name,
            tier=character.tier,
            role=character.role,
            appearance=character.appearance,
            identity_cue=character.identity_cue,
            variants=list(selection[character.character_id].variants),
        )
        for character in bible.characters
    ]


def variant_maps(
    chapters: Sequence[Chapter],
    bible: StoryBible,
    record: Ledger | None = None,
    *,
    selection: dict[str, LookSelection] | None = None,
) -> list[Chapter]:
    """`chapters` with every scene's `character_variants` computed.

    For each character in a scene, the latest look *the bundle carries*
    (`select_looks`) that has begun by that scene: one that began at an
    earlier chapter, or earlier in this one — a scar taken in scene twelve is
    not drawn in scene three. So no scene can select a look before its
    `from_chapter`, which the contract refuses, nor one the bundle does not
    carry.

    Whatever the chapters already carried is replaced: the map follows from
    the record, and the record is rebuilt with every gate rewrite.
    """
    selection = selection if selection is not None else select_looks(chapters, bible, record)
    mapped: list[Chapter] = []
    for chapter in chapters:
        number = _number(chapter.chapter_id)
        scenes = []
        for position, scene in enumerate(chapter.scenes):
            chosen: dict[str, str] = {}
            for cid in scene.characters_in_scene:
                found = selection.get(cid)
                drawn = found.drawn_at((number, position)) if found is not None else None
                if drawn is not None:
                    chosen[cid] = drawn
            scenes.append(scene.model_copy(update={"character_variants": chosen}))
        mapped.append(chapter.model_copy(update={"scenes": scenes}))
    return mapped


def looks_report(
    chapters: Sequence[Chapter],
    bible: StoryBible,
    record: Ledger | None = None,
    *,
    selection: dict[str, LookSelection] | None = None,
) -> list[dict]:
    """The characters whose looks a bundle of `chapters` had to choose —
    every rule but `all` — as `quality_report.json`'s `looks` records them:
    which looks it carries, which it drops, and how many scenes are drawn
    behind the story and by how much. Empty when everyone's looks fit."""
    selection = selection if selection is not None else select_looks(chapters, bible, record)
    return [s.report() for s in selection.values() if s.rule != CARRY_ALL]


def variant_notes(script: Script) -> list[str]:
    """What in a script's choice of looks production would guess at, or may be a slip.

    For `validate`, which recomputes no look — they come from the record —
    and refuses none the contract accepts (a look used before its chapter
    is refused at parse time). So these are notes, never a verdict: a v1
    whose appearance a hand edit left different from its character's, a
    scene that shows a character with several looks and chooses none, and a
    scene that chooses a look an earlier chapter already replaced — legal, a
    flashback say, but worth a second look after a hand edit. A bundle
    written before looks were computed carries none and gets no notes.
    """
    notes: list[str] = []
    cast = {c.character_id: c for c in script.characters}
    # v1 is the base look written twice. A hand edit to one copy stales v1's
    # reference art (`compute_hashes` covers both), but production draws each
    # look from `variants`, so an edit only to the character's line changes
    # nothing it draws.
    for character in script.characters:
        first = next((v for v in character.variants if v.variant_id == "v1"), None)
        if first is not None and first.appearance != character.appearance:
            notes.append(
                f"{character.character_id}: v1's appearance differs from the "
                "character's; every look is drawn from `variants`, so make the "
                "two the same"
            )
    for chapter in script.chapters:
        for scene in chapter.scenes:
            for cid in scene.characters_in_scene:
                character = cast.get(cid)
                if character is None or not character.variants:
                    continue
                chosen = scene.character_variants.get(cid)
                if chosen is None:
                    if len(character.variants) > 1:
                        notes.append(
                            f"scene {scene.scene_id}: {cid} has "
                            f"{len(character.variants)} looks and the scene chooses "
                            "none, so production would pick one by chapter"
                        )
                    continue
                ids = [v.variant_id for v in character.variants]
                if chosen not in ids:
                    continue  # the contract refuses it; nothing to add
                # Later in the list is later in the story; one that began in
                # an earlier chapter has replaced the chosen look by now. One
                # that began in this chapter may begin after this scene.
                newer = [
                    v
                    for v in character.variants[ids.index(chosen) + 1 :]
                    if v.from_chapter < chapter.chapter_id
                ]
                if newer:
                    notes.append(
                        f"scene {scene.scene_id} ({chapter.chapter_id}): {cid} is "
                        f"drawn as {chosen}, though {newer[-1].variant_id} has "
                        f"applied since {newer[-1].from_chapter}"
                    )
    return notes


__all__ = [
    "CARRY_ABSENT",
    "CARRY_ALL",
    "CARRY_SELECTED",
    "CARRY_SPAN",
    "FIRST_CHAPTER",
    "LookSelection",
    "contract_cast",
    "looks_report",
    "select_looks",
    "variant_maps",
    "variant_notes",
]
