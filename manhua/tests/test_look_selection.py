"""Which of a character's looks a bundle carries. PRD 8.3.

The record keeps every change of look, in story order, each with the id of
its place (`Ledger._add_look`); a bundle carries at most `MAX_VARIANTS` per
character, chosen at assembly for its own chapters (`appearance
.select_looks`). The ledger used to fold a fifth change into the fourth look,
which kept the fourth's start, and every scene from there on was drawn in a
transformation that had not happened yet — some 150 scenes of one character
in a live checkpoint. What is tested here is what makes the choice safe:

* **never ahead of the story** — no scene is drawn in a look that begins
  after it, whatever the changes, the parts, or a scene cut by hand;
* **the bound is read, not written in** — at most `MAX_VARIANTS`, whatever
  it is set to;
* **a delivered part never changes** — its choice depends on its own chapters
  and the record up to its end, and the runner compares each part as its own
  build would make it;
* **optimal** — checked against every subset on small instances;
* **nothing changes for a bundle whose looks fit** — byte for byte against
  the build before the choice existed;
* **an old checkpoint is refolded** — every change back in the record, the
  fold's notices gone, the next change numbered after them.
"""

from __future__ import annotations

import itertools
import json
import math
import random
from pathlib import Path

import pytest
from tests.test_bible import APPEARANCE, bible_payload
from tests.test_gate_rounds import build, closes, distinct, plan, provider, states
from tests.test_ledger import TIERS

from mnp_core.infra.hashing import variant_hash
from mnp_core.models.bundle import compute_hashes
from mnp_core.models.script import VARIANT_ID_RE, Chapter, Character, Scene, Script, Variant
from mnp_story import appearance
from mnp_story.appearance import (
    CARRY_ABSENT,
    CARRY_ALL,
    CARRY_SELECTED,
    CARRY_SPAN,
    FIRST_CHAPTER,
    _begins,
    _choose,
    _positions,
    contract_cast,
    looks_report,
    select_looks,
    variant_maps,
)
from mnp_story.bundle import build_script, write_story
from mnp_story.duration import plan_duration
from mnp_story.ledger import (
    LEGACY_LOOK_FOLD_MARK,
    MAX_LOOKS_SHOWN,
    Ledger,
    VariantRecord,
    fold_update,
    is_capacity_notice,
    join_deltas,
)
from mnp_story.models import (
    MAX_LOOK_DELTA,
    MAX_RECORDED_LOOKS,
    MAX_VARIANTS,
    AppearanceChange,
    LedgerUpdate,
    StoryBible,
)
from mnp_story.runner import _merge_ledgers, _rejection
from mnp_story.state import StoryState

NAMES = {"noh_kiyan": "Noh Kiyan", "seo_danbi": "Seo Danbi"}
IDS = {name: cid for cid, name in NAMES.items()}
PLAN = plan_duration(1200, chapter_target_s=600)
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def bible() -> StoryBible:
    return StoryBible.model_validate(bible_payload()).finalise()


def _number(chapter_id: str) -> int:
    return int(chapter_id.removeprefix("ch_"))


def scene(sid: str, cast=("noh_kiyan",)) -> Scene:
    return Scene(
        scene_id=sid,
        narration=f"The runner crossed threshold {sid} and paid for it.",
        image_prompt="a lone figure at a sealing gate, rain, low angle",
        characters_in_scene=list(cast),
    )


def chapters_from(first_chapter: int, first_scene: int, sizes, cast=("noh_kiyan",)):
    out, number = [], first_scene
    for offset, size in enumerate(sizes):
        index = first_chapter + offset
        out.append(
            Chapter(
                chapter_id=f"ch_{index:02d}",
                title=f"Chapter {index}",
                scenes=[scene(f"{number + i:04d}", cast) for i in range(size)],
            )
        )
        number += size
    return out


def look(vid: str, chapter: str, sid: str, tag: str = "", **kw) -> VariantRecord:
    return VariantRecord(
        variant_id=vid,
        from_chapter=chapter,
        scene_id=sid,
        appearance=f"{APPEARANCE} {tag or vid}.",
        appearance_delta=kw.pop("appearance_delta", f"change {tag or vid}"),
        **kw,
    )


def record_of(name: str, *looks: VariantRecord) -> Ledger:
    ledger = Ledger()
    ledger.appearances[name] = list(looks)
    return ledger


def maps_of(chapters, cid: str = "noh_kiyan") -> dict[str, str | None]:
    return {s.scene_id: s.character_variants.get(cid) for c in chapters for s in c.scenes}


# ---------------------------------------------------------------------------
# Random stories, recorded as a run records them
# ---------------------------------------------------------------------------


def random_story(rng: random.Random, *, most_parts: int = 4, most_changes: int = 3):
    """1 to `most_parts` parts of 2-4 chapters of 10-14 scenes, each scene
    showing a random share of the cast, and changes of look folded through
    `Ledger._record_looks`, the path a run takes: several in a chapter, some
    citing a scene the chapter does not hold (kept from its last). Returns
    each part's chapters and its record as its last chapter left it."""
    parts: list[list[Chapter]] = []
    number = chapter = 1
    for _ in range(rng.randint(1, most_parts)):
        mine = []
        for _ in range(rng.randint(2, 4)):
            size = rng.randint(10, 14)
            mine.append(
                Chapter(
                    chapter_id=f"ch_{chapter:02d}",
                    title=f"Chapter {chapter}",
                    scenes=[
                        scene(
                            f"{number + i:04d}",
                            [cid for cid in NAMES if rng.random() < 0.6],
                        )
                        for i in range(size)
                    ],
                )
            )
            number += size
            chapter += 1
        parts.append(mine)
    ledger = Ledger()
    records: list[Ledger] = []
    tag = 0
    for mine in parts:
        for ch in mine:
            changes = []
            for name in NAMES.values():
                for _ in range(rng.choice([0, 0, 0, 1, 1, 2, most_changes])):
                    tag += 1
                    cited = rng.choice(ch.scenes).scene_id if rng.random() < 0.8 else "9999"
                    changes.append(
                        AppearanceChange(
                            name=name,
                            scene_id=cited,
                            appearance_delta=f"change number {tag}",
                            appearance=f"{APPEARANCE} After change {tag}.",
                            identity_cue=f"{name}, after change {tag}" if tag % 3 else "",
                        )
                    )
            ledger._record_looks(changes, ch, {})
        records.append(ledger.model_copy(deep=True))
    return parts, records


def global_positions(parts) -> dict[str, tuple[int, int]]:
    return {
        s.scene_id: (_number(c.chapter_id), i)
        for mine in parts
        for c in mine
        for i, s in enumerate(c.scenes)
    }


def assert_never_ahead(chapters, record: Ledger, where: dict[str, tuple[int, int]]) -> None:
    """Every scene draws a look that has begun by it, in story order."""
    begun_at: dict[tuple[str, str], tuple[int, float]] = {}
    for name, looks in record.appearances.items():
        for entry in looks:
            begun_at[(IDS[name], entry.variant_id)] = where.get(
                entry.scene_id, (_number(entry.from_chapter), math.inf)
            )
    for chapter in chapters:
        for position, sc in enumerate(chapter.scenes):
            # In story order as first written: a cut moves no scene's place.
            here = where.get(sc.scene_id, (_number(chapter.chapter_id), position))
            assert set(sc.character_variants) == set(sc.characters_in_scene)
            for cid, vid in sc.character_variants.items():
                if vid == "v1":
                    continue
                assert begun_at[(cid, vid)] <= here, (
                    f"{sc.scene_id}: {cid} drawn as {vid}, which begins at "
                    f"{begun_at[(cid, vid)]}"
                )


class TestNeverAheadOfTheStory:
    @pytest.mark.parametrize("seed", range(40))
    def test_every_part_of_a_random_story(self, bible, seed: int) -> None:
        rng = random.Random(seed)
        parts, records = random_story(rng)
        where = global_positions(parts)
        for number, (mine, record) in enumerate(zip(parts, records, strict=True), start=1):
            script = build_script(
                bible, PLAN, mine, bundle_id=f"part_{number:02d}", record=record
            )
            reloaded = Script.model_validate(script.model_dump(mode="json"))
            assert_never_ahead(reloaded.chapters, record, where)
            for character in reloaded.characters:
                assert len(character.variants) <= MAX_VARIANTS

    @pytest.mark.parametrize("seed", range(20))
    def test_a_scene_cut_by_hand_puts_its_look_after_its_chapter(self, bible, seed) -> None:
        """A look whose scene is gone begins after its chapter, while a later
        look of the same chapter may begin earlier in it: the begins are no
        longer in story order, and still nothing is drawn ahead."""
        rng = random.Random(1000 + seed)
        parts, records = random_story(rng, most_parts=2, most_changes=4)
        where = global_positions(parts)
        for number, (mine, record) in enumerate(zip(parts, records, strict=True), start=1):
            cited = [e.scene_id for looks in record.appearances.values() for e in looks]
            cut = [
                c.model_copy(
                    update={"scenes": [s for s in c.scenes if s.scene_id not in cited[:3]]}
                )
                for c in mine
            ]
            if any(len(c.scenes) < 5 for c in cut) or sum(len(c.scenes) for c in cut) < 20:
                continue
            script = build_script(
                bible, PLAN, cut, bundle_id=f"cut_{number:02d}", record=record
            )
            reloaded = Script.model_validate(script.model_dump(mode="json"))
            assert_never_ahead(reloaded.chapters, record, where)


class TestTheBoundIsRead:
    @pytest.mark.parametrize("cap", [2, 6, 8])
    def test_at_most_the_bound_whatever_it_is(self, bible, monkeypatch, cap: int) -> None:
        monkeypatch.setattr(appearance, "MAX_VARIANTS", cap)
        for seed in range(25):
            parts, records = random_story(random.Random(seed), most_changes=4)
            where = global_positions(parts)
            for mine, record in zip(parts, records, strict=True):
                chosen = select_looks(mine, bible, record)
                for found in chosen.values():
                    assert len(found.carried) <= cap
                    assert len(set(found.carried)) == len(found.carried)
                    assert all(VARIANT_ID_RE.fullmatch(v) for v in found.carried)
                    assert found.rule != CARRY_ALL or len(found.recorded) <= cap
                assert_never_ahead(
                    variant_maps(mine, bible, record, selection=chosen), record, where
                )
                if cap <= 4:  # the contract's own bound
                    build_script(bible, PLAN, mine, bundle_id="bound", record=record)

    def test_a_bound_of_six_carries_what_four_could_not(self, bible, monkeypatch) -> None:
        chapters = chapters_from(1, 1, [10, 10])
        record = record_of(
            "Noh Kiyan",
            *[
                look(f"v{n}", "ch_01" if n < 5 else "ch_02", f"{n * 3:04d}")
                for n in range(2, 7)
            ],
        )
        assert select_looks(chapters, bible, record)["noh_kiyan"].rule == CARRY_SELECTED
        monkeypatch.setattr(appearance, "MAX_VARIANTS", 6)
        assert select_looks(chapters, bible, record)["noh_kiyan"].rule == CARRY_ALL


class TestADeliveredPartNeverChanges:
    @pytest.mark.parametrize("seed", range(30))
    def test_a_part_depends_only_on_its_own_chapters_and_record(self, bible, seed) -> None:
        """Built from the story's final record — every later part's looks in
        it — a part is what it was when it was written."""
        parts, records = random_story(random.Random(2000 + seed))
        final = records[-1]
        for number, (mine, record) in enumerate(zip(parts, records, strict=True), start=1):
            own = build_script(bible, PLAN, mine, bundle_id=f"p{number:02d}", record=record)
            later = build_script(bible, PLAN, mine, bundle_id=f"p{number:02d}", record=final)
            assert own == later

    @pytest.mark.parametrize("seed", range(30))
    def test_an_id_is_one_look_in_every_part(self, bible, seed) -> None:
        parts, records = random_story(random.Random(3000 + seed))
        seen: dict[tuple[str, str], tuple] = {}
        for number, (mine, record) in enumerate(zip(parts, records, strict=True), start=1):
            script = build_script(bible, PLAN, mine, bundle_id=f"p{number:02d}", record=record)
            for character in script.characters:
                for variant in character.variants:
                    key = (character.character_id, variant.variant_id)
                    value = (variant.from_chapter, variant.appearance, variant.identity_cue)
                    assert seen.setdefault(key, value) == value, key


# ---------------------------------------------------------------------------
# The choice itself
# ---------------------------------------------------------------------------


def brute_key(chosen, weights):
    """The objective of carrying `chosen` (sorted, record order), computed
    scene by scene: each look's scenes drawn in the latest carried at or
    before it."""
    square = linear = behind = 0
    for u, w in enumerate(weights):
        lag = u - max(s for s in chosen if s <= u)
        square, linear = square + w * lag * lag, linear + w * lag
        behind += w if lag else 0
    return (square, linear, behind, len(chosen), -sum(1 << s for s in chosen))


class TestTheChoiceIsOptimal:
    @pytest.mark.parametrize("seed", range(200))
    def test_against_every_subset(self, seed: int) -> None:
        rng = random.Random(seed)
        n = rng.randint(2, 9)
        cap = rng.randint(1, min(4, n - 1))
        weights = [rng.choice([0, 0, 1, 3, 7, 12, 20]) for _ in range(n)]
        best = min(
            (
                (brute_key((0, *rest), weights), (0, *rest))
                for size in range(cap)
                for rest in itertools.combinations(range(1, n), size)
            ),
        )[1]
        assert tuple(_choose(list(range(n)), weights, cap)) == best

    def test_the_live_checkpoints_shape(self) -> None:
        """A character whose arm turns to iron a step a chapter, weighted by
        the scenes each look is in force for: squared lag first keeps every
        stretch at most one change behind — a plain sum left the last
        chapter's twenty-five scenes two behind, the arm and the shin both
        missing."""
        weights = [12, 38, 30, 36, 39, 64, 11, 25]
        chosen = _choose(list(range(8)), weights, 4)
        assert [f"v{i + 1}" for i in chosen] == ["v1", "v3", "v5", "v7"]
        square, linear, behind, _, _ = brute_key(chosen, weights)
        assert (linear, behind) == (163, 163) and square == linear, "one behind at most"

    @pytest.mark.parametrize("seed", range(60))
    def test_select_looks_against_every_subset_of_the_begun_looks(self, bible, seed) -> None:
        """Over the real positions — looks begun in earlier parts, several in
        a chapter — no subset of the begun looks that carries the look in
        force at the first scene draws the character less behind."""
        rng = random.Random(5000 + seed)
        first_chapter = rng.randint(1, 4)
        chapters = chapters_from(first_chapter, 1 + 20 * first_chapter, [10, 10, 10])
        # Presence varies, so the weights do.
        chapters = [
            c.model_copy(
                update={
                    "scenes": [
                        s.model_copy(
                            update={
                                "characters_in_scene": ["noh_kiyan"]
                                if rng.random() < 0.7
                                else []
                            }
                        )
                        for s in c.scenes
                    ]
                }
            )
            for c in chapters
        ]
        held = [s.scene_id for c in chapters for s in c.scenes]
        looks = []
        for n in range(1, first_chapter):  # an earlier part's
            looks.append((f"ch_{n:02d}", "0000"))
        for sid in sorted(rng.sample(held, rng.randint(3, 7))):
            chapter = next(
                c.chapter_id for c in chapters if sid in {s.scene_id for s in c.scenes}
            )
            looks.append((chapter, sid))
        record = record_of(
            "Noh Kiyan", *[look(f"v{i + 2}", ch, sid) for i, (ch, sid) in enumerate(looks)]
        )
        found = select_looks(chapters, bible, record)["noh_kiyan"]
        if found.rule != CARRY_SELECTED:
            return
        where, numbers = _positions(chapters)
        begins = [(-1, -1)] + [
            _begins(e, where, numbers) for e in record.appearances["Noh Kiyan"]
        ]
        ids = ["v1"] + [e.variant_id for e in record.appearances["Noh Kiyan"]]
        scenes = [
            (_number(c.chapter_id), i)
            for c in chapters
            for i, s in enumerate(c.scenes)
            if s.characters_in_scene
        ]
        first = min(where.values())

        def in_force(pos):
            return max(j for j, b in enumerate(begins) if b <= pos)

        carry_in = in_force(first)

        def key(chosen):
            square = linear = behind = 0
            for pos in scenes:
                lag = in_force(pos) - max(j for j in chosen if begins[j] <= pos)
                square, linear, behind = square + lag * lag, linear + lag, behind + (lag > 0)
            return (square, linear, behind, len(chosen), -sum(1 << j for j in chosen))

        others = [j for j in range(len(begins)) if j != carry_in]
        best = min(
            (key(tuple(sorted((carry_in, *rest)))), tuple(sorted((carry_in, *rest))))
            for size in range(MAX_VARIANTS)
            for rest in itertools.combinations(others, size)
        )[1]
        assert found.carried == tuple(ids[j] for j in best)
        assert (found.behind, found.changes_behind) == (key(best)[2], key(best)[1])


class TestTheRules:
    def test_all_when_everything_fits(self, bible) -> None:
        chapters = chapters_from(1, 1, [10, 10])
        record = record_of(
            "Noh Kiyan", look("v2", "ch_01", "0004"), look("v3", "ch_02", "0015")
        )
        found = select_looks(chapters, bible, record)["noh_kiyan"]
        assert (found.rule, found.carried) == (CARRY_ALL, ("v1", "v2", "v3"))
        assert looks_report(chapters, bible, record) == []

    def test_span_when_the_looks_in_force_here_fit(self, bible) -> None:
        """A later part: the blueprint's look and the first changes were an
        earlier part's, and nothing here draws them."""
        chapters = chapters_from(3, 21, [10, 10])
        record = record_of(
            "Noh Kiyan",
            look("v2", "ch_01", "0003"),
            look("v3", "ch_02", "0014"),
            look("v4", "ch_03", "0025"),
            look("v5", "ch_04", "0035"),
        )
        found = select_looks(chapters, bible, record)["noh_kiyan"]
        assert (found.rule, found.carried, found.dropped) == (
            CARRY_SPAN,
            ("v3", "v4", "v5"),
            ("v1", "v2"),
        )
        assert found.behind == 0
        drawn = maps_of(variant_maps(chapters, bible, record))
        assert (drawn["0021"], drawn["0025"], drawn["0035"]) == ("v3", "v4", "v5")
        script = build_script(bible, PLAN, chapters, bundle_id="span", record=record)
        assert [v.variant_id for v in script.character("noh_kiyan").variants] == [
            "v3",
            "v4",
            "v5",
        ]

    def test_absent_carries_the_latest(self, bible) -> None:
        chapters = chapters_from(1, 1, [10, 10], cast=("seo_danbi",))
        record = record_of(
            "Noh Kiyan", *[look(f"v{n}", "ch_01", f"{n:04d}") for n in range(2, 8)]
        )
        found = select_looks(chapters, bible, record)["noh_kiyan"]
        assert (found.rule, found.carried) == (CARRY_ABSENT, ("v7",))
        assert found.variants[0].appearance_delta == "change v7", "its own, nothing joined"

    def test_selected_draws_behind_never_ahead_and_joins_what_it_skips(self, bible) -> None:
        chapters = chapters_from(1, 1, [10, 10])
        record = record_of(
            "Noh Kiyan",
            *[
                look(f"v{n}", "ch_01" if n < 5 else "ch_02", f"{(n - 1) * 3:04d}")
                for n in range(2, 8)
            ],
        )
        found = select_looks(chapters, bible, record)["noh_kiyan"]
        assert found.rule == CARRY_SELECTED and len(found.carried) == MAX_VARIANTS
        assert found.carried[0] == "v1", "the look in force at the first scene"
        assert found.behind > 0 and found.most_behind == 1
        by_id = {v.variant_id: v for v in found.variants}
        previous = 1
        for vid in found.carried[1:]:
            here = int(vid[1:])
            skipped = [f"change v{n}" for n in range(previous + 1, here + 1)]
            assert by_id[vid].appearance_delta == join_deltas(skipped)
            previous = here
        report = looks_report(chapters, bible, record)
        assert report == [found.report()]
        assert report[0]["dropped"] == [v for v in found.recorded if v not in found.carried]

    def test_selected_may_carry_fewer_than_the_bound_and_the_docs_say_so(self, bible) -> None:
        """Fewer looks carried is one of the choice's tiebreaks, so a
        character seen in a handful of scenes can carry two. PRD 8.3 and
        USAGE.md promised "the three that draw the character least behind"
        — four looks, always."""
        seen = {"0001", "0002", "0019", "0020"}
        chapters = [
            c.model_copy(
                update={
                    "scenes": [
                        s.model_copy(
                            update={
                                "characters_in_scene": (
                                    ["noh_kiyan", "seo_danbi"]
                                    if s.scene_id in seen
                                    else ["seo_danbi"]
                                )
                            }
                        )
                        for s in c.scenes
                    ]
                }
            )
            for c in chapters_from(1, 1, [10, 10])
        ]
        record = record_of(
            "Noh Kiyan",
            *[
                look(f"v{n}", "ch_01" if n < 5 else "ch_02", f"{(n - 1) * 3:04d}")
                for n in range(2, 8)
            ],
        )
        found = select_looks(chapters, bible, record)["noh_kiyan"]
        assert (found.rule, found.carried) == (CARRY_SELECTED, ("v1", "v7"))
        assert found.behind == 0
        for doc in (ROOT / "prd.md", ROOT / "USAGE.md"):
            text = " ".join(doc.read_text(encoding="utf-8").split())
            assert "the three that" not in text, doc.name
            assert "up to three more" in text, doc.name

    def test_a_joined_delta_stays_inside_the_contract(self, bible) -> None:
        chapters = chapters_from(1, 1, [10, 10])
        record = record_of(
            "Noh Kiyan",
            *[
                look(f"v{n}", "ch_01", f"{n:04d}", appearance_delta="w" * 150 + f" {n}")
                for n in range(2, 10)
            ],
        )
        script = build_script(bible, PLAN, chapters, bundle_id="long", record=record)
        for variant in script.character("noh_kiyan").variants:
            assert len(variant.appearance_delta or "") <= MAX_LOOK_DELTA

    def test_with_no_chapters_every_look_has_begun(self, bible) -> None:
        many = record_of("Noh Kiyan", *[look(f"v{n}", "ch_01", "0001") for n in range(2, 8)])
        (noh, _) = contract_cast(bible, many)
        assert [v.variant_id for v in noh.variants] == ["v7"]


class TestTheHashes:
    def test_a_looks_hash_is_its_appearance_and_cue_only(self, bible) -> None:
        """So a joined delta, or a look carried from another part, draws on
        the same reference sheets wherever it is carried."""
        one = Variant(
            variant_id="v5",
            from_chapter="ch_03",
            appearance=f"{APPEARANCE} Iron arm.",
            appearance_delta="its own",
            identity_cue="the iron-armed smith",
        )
        other = one.model_copy(
            update={"variant_id": "v9", "from_chapter": "ch_07", "appearance_delta": "a; b; c"}
        )
        assert variant_hash(one) == variant_hash(other)
        assert variant_hash(one) != variant_hash(
            one.model_copy(update={"identity_cue": "x y z"})
        )

    def test_v1_is_hashed_whether_or_not_it_is_carried(self, bible) -> None:
        """`compute_hashes` always gives each character a `v1`, the base
        look's; a part that carries no v1 has it among its hashes too.
        Production builds sheets from `variants`, never from the hash keys."""
        chapters = chapters_from(3, 21, [10, 10])
        record = record_of(
            "Noh Kiyan",
            look("v2", "ch_01", "0003"),
            look("v3", "ch_02", "0014"),
            look("v4", "ch_03", "0025"),
            look("v5", "ch_04", "0035"),
        )
        script = build_script(bible, PLAN, chapters, bundle_id="no_v1", record=record)
        noh = script.character("noh_kiyan")
        assert "v1" not in [v.variant_id for v in noh.variants]
        hashes = compute_hashes(script).characters["noh_kiyan"]
        assert set(hashes) == {"v1", "v3", "v4", "v5"}
        assert hashes["v1"] == variant_hash(noh)


# ---------------------------------------------------------------------------
# Nothing changes for a bundle whose looks fit
# ---------------------------------------------------------------------------


def old_contract_cast(bible, record):
    """`contract_cast` as it was before looks were chosen."""
    looks = record.appearances if record is not None else {}
    cast = []
    for character in bible.characters:
        variants = [
            Variant(
                variant_id="v1", from_chapter=FIRST_CHAPTER, appearance=character.appearance
            )
        ]
        variants += [
            Variant(
                variant_id=entry.variant_id,
                from_chapter=entry.from_chapter,
                appearance=entry.appearance,
                appearance_delta=entry.appearance_delta or None,
                identity_cue=entry.identity_cue or None,
            )
            for entry in (looks.get(character.name) or [])[: MAX_VARIANTS - 1]
        ]
        cast.append(
            Character(
                character_id=character.character_id,
                name=character.name,
                tier=character.tier,
                role=character.role,
                appearance=character.appearance,
                identity_cue=character.identity_cue,
                variants=variants,
            )
        )
    return cast


def old_variant_maps(chapters, bible, record):
    """`variant_maps` as it was before looks were chosen."""
    ids = {c.name: c.character_id for c in bible.characters}
    where, held = {}, set()
    for chapter in chapters:
        number = _number(chapter.chapter_id)
        held.add(number)
        for position, sc in enumerate(chapter.scenes):
            where[sc.scene_id] = (number, position)
    timelines = {cid: [((-1, -1), "v1")] for cid in ids.values()}
    for name, looks in (record.appearances if record is not None else {}).items():
        cid = ids.get(name)
        if cid is None:
            continue
        for entry in looks[: MAX_VARIANTS - 1]:
            number = _number(entry.from_chapter)
            begins = where.get(entry.scene_id)
            if begins is None or begins[0] != number:
                begins = (number, math.inf) if number in held else (number, -1)
            timelines[cid].append((begins, entry.variant_id))
    mapped = []
    for chapter in chapters:
        number = _number(chapter.chapter_id)
        scenes = []
        for position, sc in enumerate(chapter.scenes):
            chosen = {}
            for cid in sc.characters_in_scene:
                begun = [v for at, v in timelines.get(cid, []) if at <= (number, position)]
                if begun:
                    chosen[cid] = begun[-1]
            scenes.append(sc.model_copy(update={"character_variants": chosen}))
        mapped.append(chapter.model_copy(update={"scenes": scenes}))
    return mapped


class TestNothingChangesWhereTheLooksFit:
    @pytest.mark.parametrize("seed", range(80))
    def test_byte_for_byte_with_three_later_looks_or_fewer(self, bible, seed) -> None:
        rng = random.Random(7000 + seed)
        first_chapter = rng.randint(1, 5)
        chapters = chapters_from(
            first_chapter, 1 + 20 * first_chapter, [rng.randint(5, 12) for _ in range(3)]
        )
        chapters = [
            c.model_copy(
                update={
                    "scenes": [
                        s.model_copy(
                            update={
                                "characters_in_scene": [
                                    cid for cid in NAMES if rng.random() < 0.6
                                ]
                            }
                        )
                        for s in c.scenes
                    ]
                }
            )
            for c in chapters
        ]
        last = first_chapter + 2
        ledger = Ledger()
        for name in NAMES.values():
            entries = []
            spots = sorted(
                (rng.randint(1, last), rng.randint(0, 11)) for _ in range(rng.randint(0, 3))
            )
            for i, (number, position) in enumerate(spots):
                chapter = next((c for c in chapters if _number(c.chapter_id) == number), None)
                sid = (
                    chapter.scenes[position].scene_id
                    if chapter is not None and position < len(chapter.scenes)
                    else "0999"
                )
                entries.append(
                    look(
                        f"v{i + 2}",
                        f"ch_{number:02d}",
                        sid,
                        f"{name} {i}",
                        identity_cue=f"{name} cue {i}" if rng.random() < 0.5 else "",
                        appearance_delta=f"change {i}" if rng.random() < 0.8 else "",
                    )
                )
            if entries:
                ledger.appearances[name] = entries
        assert contract_cast(bible, ledger, chapters) == old_contract_cast(bible, ledger)
        assert variant_maps(chapters, bible, ledger) == old_variant_maps(
            chapters, bible, ledger
        )


# ---------------------------------------------------------------------------
# The record: every change, one id space, a bounded prompt
# ---------------------------------------------------------------------------


def a_change(
    n: int, *, name: str = "Noh Kiyan", sid: str = "0001", cue: str = "x"
) -> AppearanceChange:
    return AppearanceChange(
        name=name,
        scene_id=sid,
        appearance_delta=f"change {n}",
        appearance=f"{APPEARANCE} After change {n}.",
        identity_cue=f"{name}, after change {n}" if cue else "",
    )


class TestTheRecord:
    def test_past_the_last_id_a_change_is_noticed_not_recorded(self) -> None:
        assert VARIANT_ID_RE.fullmatch(f"v{MAX_RECORDED_LOOKS + 1}")
        assert not VARIANT_ID_RE.fullmatch(f"v{MAX_RECORDED_LOOKS + 2}")
        (chapter,) = chapters_from(1, 1, [10])
        ledger = Ledger()
        problems: list[str] = []
        for n in range(MAX_RECORDED_LOOKS + 1):
            problems += ledger._record_looks([a_change(n)], chapter, {})
        looks = ledger.appearances["Noh Kiyan"]
        assert len(looks) == MAX_RECORDED_LOOKS
        assert looks[-1].variant_id == f"v{MAX_RECORDED_LOOKS + 1}"
        (notice,) = problems
        assert is_capacity_notice(notice), "a notice, never a correction _rejection counts"
        assert "later scenes stay in v99" in notice
        chapters = chapters_from(1, 1, [10, 10])
        script = build_script(bible_(), PLAN, chapters, bundle_id="ids", record=ledger)
        assert all(
            VARIANT_ID_RE.fullmatch(v.variant_id)
            for v in script.character("noh_kiyan").variants
        )

    def test_the_prompt_shows_the_newest_looks_and_counts_the_rest(self) -> None:
        ledger = Ledger(through_chapter="ch_03")
        (chapter,) = chapters_from(1, 1, [10])
        for n in range(MAX_LOOKS_SHOWN + 3):
            ledger._record_looks([a_change(n)], chapter, {})
        text = ledger.render()
        line = next(x for x in text.splitlines() if x.startswith("- Noh Kiyan:"))
        assert line.startswith("- Noh Kiyan: [3 earlier not shown]; change 3 (ch_01)")
        assert "change 2 (" not in line
        assert len(ledger.appearances["Noh Kiyan"]) == MAX_LOOKS_SHOWN + 3, (
            "the record keeps all"
        )

    def test_the_budget_measures_the_same_bounded_looks(self) -> None:
        """Compaction merges no look, so looks no prompt shows must not be
        what trips it."""
        (chapter,) = chapters_from(1, 1, [10])
        few, many = Ledger(through_chapter="ch_03"), Ledger(through_chapter="ch_03")
        for n in range(MAX_LOOKS_SHOWN):
            few._record_looks([a_change(n)], chapter, {})
        for n in range(60):
            many._record_looks([a_change(n % MAX_LOOKS_SHOWN)], chapter, {})
        assert many.approx_tokens() - few.approx_tokens() <= 8

    def test_a_parallel_record_numbers_and_chooses_as_the_sequential_one(self, bible) -> None:
        """Each arc folded alone and merged in story order gives the ids, the
        cues and the per-part choice the sequential fold gives."""
        rng = random.Random(11)
        chapters = chapters_from(1, 1, [10] * 6)
        updates = []
        for chapter in chapters:
            changes = [
                a_change(
                    len(updates) * 10 + k,
                    name=rng.choice(list(NAMES.values())),
                    sid=rng.choice(chapter.scenes).scene_id,
                    cue="x" if rng.random() < 0.5 else "",
                ).model_dump()
                for k in range(rng.randint(0, 3))
            ]
            updates.append(
                LedgerUpdate.model_validate(
                    {"protagonist_tier": "E", "appearance_changes": changes}
                )
            )
        sequential = Ledger()
        for chapter, update in zip(chapters, updates, strict=True):
            fold_update(sequential, update, chapter, tier_ladder=TIERS, quiet=True)
        arcs = []
        for start in (0, 2, 4):
            arc = Ledger()
            for chapter, update in zip(
                chapters[start : start + 2], updates[start : start + 2], strict=True
            ):
                fold_update(arc, update, chapter, tier_ladder=TIERS, quiet=True)
            arcs.append(arc)
        merged = _merge_ledgers(arcs)
        assert merged.appearances == sequential.appearances
        assert sum(len(v) for v in sequential.appearances.values()) > MAX_VARIANTS
        for part in (chapters[:3], chapters[3:]):
            assert select_looks(part, bible, merged) == select_looks(part, bible, sequential)


def bible_() -> StoryBible:
    return StoryBible.model_validate(bible_payload()).finalise()


# ---------------------------------------------------------------------------
# A rewrite may not move a later look, past the old fourth too
# ---------------------------------------------------------------------------


def five_looks(*extra: tuple[str, str, str]) -> Ledger:
    looks = [
        ("ch_01", "0003"),
        ("ch_02", "0015"),
        ("ch_03", "0025"),
        ("ch_04", "0035"),
        ("ch_05", "0045"),
    ]
    looks = sorted([*looks, *[(c, s) for c, s, _ in extra]])
    return record_of(
        "Noh Kiyan",
        *[look(f"v{i + 2}", c, s, f"{c}-{s}") for i, (c, s) in enumerate(looks)],
    )


def rejection(chapter_id: str, before: Ledger, after: Ledger, *, later: bool = True) -> str:
    from mnp_story.gates import GateReport

    return _rejection(
        chapter_id,
        audit_before=None,
        audit_after=None,
        problems_before={},
        problems_after={},
        report_before=GateReport(results=[]),
        report_after=GateReport(results=[]),
        story_before=before,
        story_after=after,
        later_chapters=later,
    )


class TestARewritePastTheOldFourth:
    def test_adding_a_look_ahead_of_later_ones_is_discarded(self) -> None:
        before = five_looks()
        after = five_looks(("ch_02", "0018", ""))
        reason = rejection("ch_02", before, after)
        assert "moves Noh Kiyan's later looks (v4 from ch_03" in reason
        assert not rejection("ch_02", before, after, later=False)

    def test_dropping_one_of_two_looks_ahead_of_later_ones_is_discarded(self) -> None:
        before = five_looks(("ch_02", "0018", ""))
        after = five_looks()
        assert "moves Noh Kiyan's later looks" in rejection("ch_02", before, after)

    def test_adding_one_after_every_other_is_kept(self) -> None:
        before = five_looks()
        after = five_looks(("ch_05", "0048", ""))
        assert not rejection("ch_05", before, after)


# ---------------------------------------------------------------------------
# The runner compares each part as its own build makes it
# ---------------------------------------------------------------------------


def looks_change(sid: str, n: int) -> dict:
    return {
        "name": "Noh Kiyan",
        "scene_id": sid,
        "appearance_delta": f"change {n}",
        "appearance": f"{APPEARANCE} After change {n}.",
        "identity_cue": f"Noh Kiyan, after change {n}",
    }


def two_part_story():
    """Part one holds five changes of look, more than a bundle carries;
    part two two more."""
    return provider(
        prose={f"ch_{n:02d}": [distinct(t)] for n, t in enumerate("abcd", start=1)},
        ledger={
            "ch_01": [
                states(
                    appearance_changes=[
                        looks_change(s, n) for n, s in ((1, "0002"), (2, "0005"), (3, "0009"))
                    ]
                )
            ],
            "ch_02": [
                closes(
                    "question for part 1",
                    "0014",
                    appearance_changes=[looks_change("0016", 4), looks_change("0020", 5)],
                )
            ],
            "ch_03": [states(appearance_changes=[looks_change("0027", 6)])],
            "ch_04": [
                closes(
                    "question for part 2", "0038", appearance_changes=[looks_change("0041", 7)]
                )
            ],
        },
        arcs=4,
        parts=2,
    )


def read_script(path) -> Script:
    return Script.model_validate_json(path.read_text(encoding="utf-8"))


class TestTheRunnerComparesPartByPart:
    def _written(self, tmp_path):
        path = tmp_path / ".work" / "story_state.json"
        first = build(two_part_story(), arcs=4, parts=2, state_path=path, through_part=1).run(
            "p"
        )
        write_story(tmp_path, first, plan(4, 2), premise="p", generator="g", models={})
        runner = build(
            two_part_story(), arcs=4, parts=2, state_path=path, resume=True, through_part=2
        )
        result = runner.run("p")
        write_story(tmp_path, result, plan(4, 2), premise="p", generator="g", models={})
        return runner, result, path

    def test_a_part_whose_looks_were_chosen_is_not_read_as_edited(self, tmp_path) -> None:
        runner, result, path = self._written(tmp_path)
        assert not any("differs from the checkpoint" in w for w in result.warnings)
        assert not any("was edited after" in w for w in result.warnings)
        state = StoryState.model_validate_json(path.read_text("utf-8"))
        parts = runner.parts_of(state)
        one = tmp_path / "part_01" / "script.json"
        on_disk = read_script(one)
        assert len(on_disk.character("noh_kiyan").variants) == MAX_VARIANTS
        assert runner.edited_chapters(state, parts, parts[0], one) == []
        assert runner.edited_fields(state, parts, parts[0], one) == []
        built = runner.part_script(state, parts, parts[0])
        assert built.characters == on_disk.characters and built.chapters == on_disk.chapters

    def test_the_story_record_over_every_chapter_would_have_read_it_as_edited(
        self, tmp_path
    ) -> None:
        """The guard's reason: mapped with the story's record over all the
        chapters, part one's choice is not the one it shipped with."""
        _, _, path = self._written(tmp_path)
        state = StoryState.model_validate_json(path.read_text("utf-8"))
        whole = variant_maps(state.chapters, state.bible, state.ledger)
        on_disk = read_script(tmp_path / "part_01" / "script.json")
        assert maps_of(whole[:2]) != maps_of(on_disk.chapters)

    def test_a_look_chosen_by_hand_is_still_an_edit(self, tmp_path) -> None:
        runner, _, path = self._written(tmp_path)
        one = tmp_path / "part_01" / "script.json"
        data = json.loads(one.read_text("utf-8"))
        data["chapters"][1]["scenes"][-1]["character_variants"]["noh_kiyan"] = "v1"
        one.write_text(json.dumps(data), encoding="utf-8")
        state = StoryState.model_validate_json(path.read_text("utf-8"))
        parts = runner.parts_of(state)
        assert runner.edited_chapters(state, parts, parts[0], one) == ["ch_02"]

    @pytest.mark.parametrize("asked", ["", "part_02"])
    def test_show_cast_names_every_part_that_draws_each_look(self, tmp_path, asked) -> None:
        """At the story or at its last part: every recorded look, and each
        part whose bundle carries it — siblings found by their manifests."""
        from typer.testing import CliRunner

        from mnp_story.cli import app

        self._written(tmp_path)
        carried = {
            n: {
                v.variant_id
                for v in read_script(tmp_path / f"part_0{n}" / "script.json")
                .character("noh_kiyan")
                .variants
            }
            for n in (1, 2)
        }
        shown = CliRunner().invoke(
            app, ["show", str(tmp_path / asked), "--what", "cast", "--json"]
        )
        assert shown.exit_code == 0, shown.output
        cast = {c["character_id"]: c for c in json.loads(shown.stdout)["cast"]}
        looks = {v["variant_id"]: v["parts"] for v in cast["noh_kiyan"]["variants"]}
        assert list(looks) == [f"v{n}" for n in range(1, 9)]
        for vid, parts in looks.items():
            assert parts == [n for n in (1, 2) if vid in carried[n]], vid

    def test_each_id_is_one_look_in_both_parts_and_nothing_is_ahead(self, tmp_path) -> None:
        _, result, _ = self._written(tmp_path)
        one = read_script(tmp_path / "part_01" / "script.json")
        two = read_script(tmp_path / "part_02" / "script.json")
        seen = {}
        for script in (one, two):
            for variant in script.character("noh_kiyan").variants:
                value = (variant.from_chapter, variant.appearance, variant.identity_cue)
                assert seen.setdefault(variant.variant_id, value) == value
        where = {
            s.scene_id: (_number(c.chapter_id), i)
            for script in (one, two)
            for c in script.chapters
            for i, s in enumerate(c.scenes)
        }
        for script in (one, two):
            assert_never_ahead(script.chapters, result.ledger, where)
        quality = json.loads((tmp_path / "part_01" / "quality_report.json").read_text("utf-8"))
        (entry,) = quality["looks"]
        assert entry["character_id"] == "noh_kiyan" and entry["rule"] == CARRY_SELECTED
        assert entry["carried"] == [v.variant_id for v in one.character("noh_kiyan").variants]


# ---------------------------------------------------------------------------
# A checkpoint an earlier build folded
# ---------------------------------------------------------------------------


def fold_the_old_way(looks: list[dict]) -> list[dict]:
    """What the earlier build stored: the first three, and every change after
    them folded into the third — its appearance replaced, its delta joined,
    its start kept."""
    kept = [dict(x) for x in looks[: MAX_VARIANTS - 1]]
    for extra in looks[MAX_VARIANTS - 1 :]:
        kept[-1]["appearance"] = extra["appearance"]
        kept[-1]["appearance_delta"] = join_deltas(
            [kept[-1]["appearance_delta"], extra["appearance_delta"]]
        )
    return kept


def migrating_story():
    """Seven changes in part one, as the live checkpoint holds for one
    character, and one more in part two."""
    changes = [(1, "0002"), (2, "0005"), (3, "0009")]
    return provider(
        prose={f"ch_{n:02d}": [distinct(t)] for n, t in enumerate("abcd", start=1)},
        ledger={
            "ch_01": [states(appearance_changes=[looks_change(s, n) for n, s in changes])],
            "ch_02": [
                closes(
                    "question for part 1",
                    "0014",
                    appearance_changes=[
                        looks_change(s, n)
                        for n, s in ((4, "0015"), (5, "0017"), (6, "0020"), (7, "0023"))
                    ],
                )
            ],
            "ch_03": [states(appearance_changes=[looks_change("0027", 8)])],
            "ch_04": [closes("question for part 2", "0038")],
        },
        arcs=4,
        parts=2,
    )


class TestAnOldFoldedCheckpoint:
    def _folded(self, tmp_path):
        path = tmp_path / ".work" / "story_state.json"
        build(migrating_story(), arcs=4, parts=2, state_path=path, through_part=1).run("p")
        raw = json.loads(path.read_text(encoding="utf-8"))
        looks = raw["ledger"]["appearances"]["Noh Kiyan"]
        assert len(looks) == 7, "every change is on the record as this build writes it"
        raw["ledger"]["appearances"]["Noh Kiyan"] = fold_the_old_way(looks)
        notices = [
            f"ch_02 ledger: Noh Kiyan: a change of look in ch_02 (change {n}) is past the "
            f"{MAX_VARIANTS}{LEGACY_LOOK_FOLD_MARK}v4, from ch_01"
            for n in (4, 5, 6, 7)
        ]
        raw["chapter_warnings"] = [*raw.get("chapter_warnings", []), *notices]
        path.write_text(json.dumps(raw), encoding="utf-8")
        return path

    def test_the_refold_puts_every_change_back_and_drops_the_notices(self, tmp_path) -> None:
        path = self._folded(tmp_path)
        runner = build(migrating_story(), arcs=4, parts=2, state_path=path, resume=True)
        state = StoryState.model_validate_json(path.read_text("utf-8"))
        assert len(state.ledger.appearances["Noh Kiyan"]) == MAX_VARIANTS - 1
        parts = runner.parts_of(state)
        runner._refold_looks(state.bible, state.outline, state, parts)
        looks = state.ledger.appearances["Noh Kiyan"]
        assert [(v.variant_id, v.from_chapter) for v in looks] == [
            ("v2", "ch_01"),
            ("v3", "ch_01"),
            ("v4", "ch_01"),
            ("v5", "ch_02"),
            ("v6", "ch_02"),
            ("v7", "ch_02"),
            ("v8", "ch_02"),
        ]
        assert [v.appearance_delta for v in looks] == [f"change {n}" for n in range(1, 8)]
        assert not any(LEGACY_LOOK_FOLD_MARK in w for w in state.chapter_warnings)
        again = state.model_copy(deep=True)
        runner._refold_looks(again.bible, again.outline, again, parts)
        assert again == state, "idempotent"

    def test_a_resume_numbers_the_next_change_after_all_of_them(self, tmp_path) -> None:
        path = self._folded(tmp_path)
        prov = migrating_story()
        result = build(prov, arcs=4, parts=2, state_path=path, resume=True, through_part=2).run(
            "p"
        )
        looks = result.ledger.appearances["Noh Kiyan"]
        assert [v.variant_id for v in looks] == [f"v{n}" for n in range(2, 10)]
        assert looks[-1].from_chapter == "ch_03"
        # The next chapter was written against the refolded record, not the fold.
        (prose,) = [u for u in prov.users("prose") if "CHAPTER ch_03:" in u]
        assert "[1 earlier not shown]" in prose and "change 6 (ch_02)" in prose
        assert not any(LEGACY_LOOK_FOLD_MARK in w for w in result.warnings)
        saved = StoryState.model_validate_json(path.read_text("utf-8"))
        assert not any(LEGACY_LOOK_FOLD_MARK in w for w in saved.chapter_warnings)
        write_story(tmp_path, result, plan(4, 2), premise="p", generator="g", models={})
        scripts = [read_script(tmp_path / f"part_0{n}" / "script.json") for n in (1, 2)]
        where = {
            s.scene_id: (_number(c.chapter_id), i)
            for script in scripts
            for c in script.chapters
            for i, s in enumerate(c.scenes)
        }
        for script in scripts:
            assert_never_ahead(script.chapters, result.ledger, where)
            assert len(script.character("noh_kiyan").variants) <= MAX_VARIANTS

    def test_with_nothing_to_refold_the_stored_looks_stand_and_it_says_so(
        self, tmp_path
    ) -> None:
        path = self._folded(tmp_path)
        runner = build(migrating_story(), arcs=4, parts=2, state_path=path, resume=True)
        state = StoryState.model_validate_json(path.read_text("utf-8"))
        state.chapter_updates.pop("ch_01")
        stored = [v.model_copy() for v in state.ledger.appearances["Noh Kiyan"]]
        runner._refold_looks(state.bible, state.outline, state, runner.parts_of(state))
        assert state.ledger.appearances["Noh Kiyan"] == stored
        assert any("cannot be refolded" in w for w in state.chapter_warnings)


# ---------------------------------------------------------------------------
# What the operator sees
# ---------------------------------------------------------------------------


def many_looks_story():
    return provider(
        prose={"ch_01": [distinct("a")], "ch_02": [distinct("b")]},
        ledger={
            "ch_01": [
                states(
                    appearance_changes=[
                        looks_change(s, n) for n, s in ((1, "0002"), (2, "0004"), (3, "0006"))
                    ]
                )
            ],
            "ch_02": [
                closes(
                    "what it wants",
                    "0014",
                    appearance_changes=[looks_change("0016", 4), looks_change("0018", 5)],
                )
            ],
        },
    )


class TestWhatTheOperatorSees:
    def test_show_cast_lists_every_recorded_look_and_who_draws_it(self, tmp_path) -> None:
        from typer.testing import CliRunner

        from mnp_story.cli import NOT_DRAWN, app

        result = build(many_looks_story()).run("p")
        write_story(tmp_path, result, plan(), premise="p", generator="g", models={})
        carried = [
            v.variant_id
            for v in read_script(tmp_path / "script.json").character("noh_kiyan").variants
        ]
        cli = CliRunner()
        shown = cli.invoke(app, ["show", str(tmp_path), "--what", "cast", "--json"])
        assert shown.exit_code == 0, shown.output
        cast = {c["character_id"]: c for c in json.loads(shown.stdout)["cast"]}
        looks = cast["noh_kiyan"]["variants"]
        assert [v["variant_id"] for v in looks] == [f"v{n}" for n in range(1, 7)]
        assert {v["variant_id"] for v in looks if v["parts"] == [1]} == set(carried)
        assert [v["variant_id"] for v in looks if v["parts"] == []] == [
            f"v{n}" for n in range(1, 7) if f"v{n}" not in carried
        ]
        assert looks[3]["appearance_delta"] == "change 3", "the record's own delta"
        human = cli.invoke(app, ["show", str(tmp_path), "--what", "cast"])
        flat = " ".join(human.stdout.split())
        assert "v2 from ch_01 (change 1)" in flat
        assert NOT_DRAWN in flat

    def test_the_console_skips_v1_by_id_not_by_place(self, tmp_path) -> None:
        """A later part may carry no v1; its first look is still listed."""
        from typer.testing import CliRunner

        from mnp_story.cli import app

        result = build(many_looks_story()).run("p")
        write_story(tmp_path, result, plan(), premise="p", generator="g", models={})
        (tmp_path / "continuity.json").unlink()  # today's view: the script's looks
        data = json.loads((tmp_path / "script.json").read_text("utf-8"))
        noh = data["characters"][0]
        first = noh["variants"][1]["variant_id"]
        noh["variants"] = noh["variants"][1:]
        for chapter in data["chapters"]:
            for sc in chapter["scenes"]:
                sc["character_variants"] = {}
        (tmp_path / "script.json").write_text(json.dumps(data), encoding="utf-8")
        human = CliRunner().invoke(app, ["show", str(tmp_path), "--what", "cast"])
        assert f"{first} from" in " ".join(human.stdout.split())

    def test_generate_says_which_looks_each_part_carries(self) -> None:
        from mnp_story.cli import _looks_carried, _looks_lines

        result = build(many_looks_story()).run("p")
        (entry,) = _looks_carried(result)
        assert entry["part"] == 1 and entry["rule"] == CARRY_SELECTED
        (line,) = _looks_lines([entry], multipart=False)
        assert (
            f"noh_kiyan: 6 looks recorded, the bundle carries {' '.join(entry['carried'])}; "
            in line
        )
        assert (
            f"{entry['behind']} of {entry['scenes']} scenes drawn up to 1 change behind" in line
        )


class TestTheEditScreen:
    def test_an_earlier_parts_look_this_part_does_not_carry_is_not_copied(self, bible) -> None:
        from mnp_web.edits import cast_choices

        one = chapters_from(1, 1, [10, 10])
        two = chapters_from(3, 21, [10, 10])
        looks = [
            look("v2", "ch_01", "0003"),
            look("v3", "ch_03", "0021"),
            look("v4", "ch_03", "0025"),
            look("v5", "ch_03", "0030"),
            look("v6", "ch_04", "0035"),
            look("v7", "ch_04", "0040"),
        ]
        first = build_script(
            bible, PLAN, one, bundle_id="saga_part_01", record=record_of("Noh Kiyan", looks[0])
        )
        second = build_script(
            bible, PLAN, two, bundle_id="saga_part_02", record=record_of("Noh Kiyan", *looks)
        )
        carried = [v.variant_id for v in second.character("noh_kiyan").variants]
        assert "v2" not in carried and maps_of(first.chapters)["0020"] == "v2"
        choices = cast_choices(second, 0, scene=None, upto=0, earlier=[first])
        noh = next(c for c in choices if c.character_id == "noh_kiyan")
        latest = second.character("noh_kiyan").variant_for("ch_03").variant_id
        assert noh.chosen == latest
        assert "scene 0020 draws them as v2, which this bundle does not carry" in noh.source
