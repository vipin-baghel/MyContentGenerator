"""Deterministic quality gates. PRD section 6.8.

Entirely offline: no LLM, no cost, no network. This is what makes G3-G5 real
rather than aspirational, and it is why these gates are the first thing worth
building — they are fully testable before a single paid call exists.

Two classes of gate:

  * STRUCTURAL (escalation, thread closure) are correctness. A story whose
    protagonist de-levels, or whose central mystery is never answered, is not
    shippable. They fail the run even after the regeneration budget is spent.
  * SOFT gates are polish. They drive bounded regeneration and then degrade to
    warnings, because stalling a run forever over a pacing statistic is worse
    than shipping with a known blemish.
"""

from __future__ import annotations

import math
import re
import statistics
import threading
import unicodedata
from collections import Counter, OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import pairwise
from pathlib import Path

from mnp_core.infra.errors import ConfigError
from mnp_core.models.script import Script

from mnp_story.models import CastDemotion, CastPromotion

_WORD_RE = re.compile(r"[\w']+", re.UNICODE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
#: Straight and typographic apostrophes, both stripped before comparison so
#: that a name copied from a styled source still matches its plain form.
_APOSTROPHES = frozenset({chr(0x27), chr(0x2019)})


class Severity(StrEnum):
    STRUCTURAL = "structural"
    SOFT = "soft"


#: Gates whose findings a chapter rewrite cannot act on, so they must not
#: drive one. `cliffhangers` reads `Chapter.cliffhanger`, which is copied from
#: the chapter plan rather than written by the prose pass; it is validated in
#: pass 1c instead, where a repair costs $0.06 rather than $0.54.
NOT_FIXABLE_BY_PROSE = frozenset({"cliffhangers"})

#: What a soft-gate failure means for the run. PRD 6.8,
#: `quality.on_gate_failure`.
#:
#: * `regenerate` — rewrite the offending chapters within budget, then degrade
#:   to warnings. The default, and the only one that spends money.
#: * `warn` — report and continue. For a draft, or when the budget is better
#:   spent elsewhere.
#: * `fail` — any gate failure aborts, soft ones included: no repair is
#:   bought, the failing part is bundled and stamped `fail`, and no later
#:   part's prose is written (`StoryRunner.repairs`, `_stops_at`). For CI,
#:   where a blemish nobody will read is still a regression.
#:
#: Structural gates ignore this entirely. A story whose protagonist de-levels
#: is not shippable under any policy, which is what makes them structural.
GATE_POLICIES = ("regenerate", "warn", "fail")


@dataclass(frozen=True)
class Finding:
    """One concrete violation, addressed to a chapter where possible."""

    message: str
    chapter_id: str | None = None
    scene_id: str | None = None
    #: What a rewrite of `chapter_id` is told, where that differs from what a
    #: report says. Reports print `message`; `instructions_for` reads this
    #: first. Gate 7 addresses a chapter with its own share of the dominant
    #: opener, which a rewrite needs put to it as a task.
    instruction: str | None = None

    def __str__(self) -> str:
        where = self.scene_id or self.chapter_id
        return f"[{where}] {self.message}" if where else self.message


@dataclass(frozen=True)
class GateResult:
    name: str
    severity: Severity
    passed: bool
    findings: list[Finding] = field(default_factory=list)
    stats: dict[str, float | int | str] = field(default_factory=dict)
    #: Rules of this gate that were not judged, each with why — today a
    #: statistical rule whose sample is too small to mean anything (the
    #: repetition ratio under `min_ngrams_for_ratio`, the opener share under
    #: `min_sentences_for_opener_gate`). Every rendering of a report says so,
    #: because a gate that did not run is not a gate that passed. Unlike
    #: `GateReport.not_run` it never degrades the verdict: a sample floor is
    #: the rule working as designed on a short part, not missing evidence, and
    #: degrading for it would mark every short part `pass_with_warnings`.
    not_judged: tuple[str, ...] = ()

    @property
    def offending_chapters(self) -> list[str]:
        """Chapters a regeneration round should target, in document order."""
        seen: list[str] = []
        for finding in self.findings:
            if finding.chapter_id and finding.chapter_id not in seen:
                seen.append(finding.chapter_id)
        return seen


@dataclass(frozen=True)
class GateReport:
    results: list[GateResult]
    #: Gates `run_gates` could not run for want of their input, one reason
    #: each — today the name gate with no protected-names list. Kept out of
    #: `results` so no reader can mistake one for a pass (CLAUDE.md: a gate
    #: that did not run is not a gate that passed). A structural gate skipped
    #: for want of evidence is the caller's to report (`GateInputs.missing`).
    not_run: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return all(r.passed for r in self.results)

    @property
    def structural_failures(self) -> list[GateResult]:
        return [r for r in self.results if not r.passed and r.severity is Severity.STRUCTURAL]

    @property
    def soft_failures(self) -> list[GateResult]:
        return [r for r in self.results if not r.passed and r.severity is Severity.SOFT]

    @property
    def verdict(self) -> str:
        """What the gates found, under the default policy."""
        return self.verdict_under("regenerate")

    def verdict_under(self, policy: str) -> str:
        """The value written to `bundle.json.gates.quality`.

        Only `fail` changes anything here: it promotes a soft failure to an
        unshippable one (and, in the runner, buys no repair and stops the
        run at the part). `regenerate` and `warn` differ in whether the
        runner spends money trying to fix the blemish, not in what the
        blemish means once it survives — a story with a pacing wobble is
        equally shippable whether or not you paid to attempt a rewrite.

        A report with a gate it could not run (`not_run`) is never a bare
        `pass`: the one word `mnp-produce` reads must not claim a check that
        did not happen. It is not a failure either, under any policy.
        """
        if self.structural_failures:
            return "fail"
        if not self.soft_failures:
            return "pass_with_warnings" if self.not_run else "pass"
        return "fail" if policy == "fail" else "pass_with_warnings"

    def chapters_to_regenerate(self) -> list[str]:
        """Union of chapters implicated by any soft failure, in document order.

        Gates in `NOT_FIXABLE_BY_PROSE` are excluded. Rewriting a chapter can
        only change what a chapter generation produces, and `cliffhanger` is
        not one of those things — it is copied from the chapter plan, so a
        missing one survives every rewrite. A measured run spent three chapter
        regenerations, $1.62, failing to fix it that way.
        """
        seen: list[str] = []
        for result in self.soft_failures:
            if result.name in NOT_FIXABLE_BY_PROSE:
                continue
            for chapter_id in result.offending_chapters:
                if chapter_id not in seen:
                    seen.append(chapter_id)
        return seen

    def instructions_for(self, chapter_id: str, *, limit: int = 8) -> list[str]:
        """What a rewrite of this chapter has to fix, in its own words.

        Gate-driven regeneration used to send none of this: the chapter was
        rewritten from the same plan with only a banned-phrase list, so a
        chapter failing the cliffhanger gate was asked to try again without
        being told it needed an ending. Three rounds of that changed nothing
        and cost a chapter generation each time.

        Findings with no chapter of their own are included for every target,
        because a corpus-wide statistic like sentence openers is still
        something an individual rewrite can help with.
        """
        out: list[str] = []
        for result in self.soft_failures:
            for finding in result.findings:
                if finding.chapter_id in (None, chapter_id):
                    out.append(f"{result.name}: {finding.instruction or finding.message}")
        return out[:limit]

    @property
    def not_judged(self) -> list[str]:
        """Every rule a gate left unjudged, as `gate: why` (`GateResult.not_judged`)."""
        return [f"{r.name}: {why}" for r in self.results for why in r.not_judged]

    def banned_additions(self) -> list[str]:
        """Phrases to feed forward as a ban list on the next attempt."""
        phrases: list[str] = []
        for result in self.results:
            for phrase in result.stats.get("_phrases", []) if result.stats else []:
                if phrase not in phrases:
                    phrases.append(str(phrase))
        return phrases


@dataclass(frozen=True)
class GateConfig:
    """Mirrors the `quality` config block. PRD section 3.2."""

    ngram_size: int = 5
    max_ngram_repeats: int = 3
    max_repetition_ratio: float = 0.015
    #: The ratio is a corpus-level statistic and needs corpus scale. On a few
    #: hundred n-grams the denominator is small enough that ordinary shared
    #: function-word sequences dominate it. The absolute `max_ngram_repeats`
    #: rule is the primary signal and holds at any size; a real three-hour
    #: script yields ~27,000 n-grams, comfortably above this floor.
    min_ngrams_for_ratio: int = 5000
    max_sentence_opener_share: float = 0.06
    sentence_opener_regen_share: float = 0.10
    #: Below this many sentences the opener share is noise, not signal: on 42
    #: sentences a 6% threshold means "no more than 2.5 may start alike", which
    #: any honest prose violates. A real script has thousands.
    min_sentences_for_opener_gate: int = 200
    duration_tolerance: float = 0.07
    #: Scene length in words. At 150 wpm this is a 10-to-20-second shot, and
    #: the spread is the point: a band of 30-45 caps the achievable pacing
    #: variance at a CV of 0.116 even with a perfectly uniform spread, which
    #: is to say it cannot produce varied pacing no matter what the prompt
    #: asks for. The mean is deliberately unchanged from that earlier band, so
    #: scene counts, costs, and duration arithmetic are identical.
    words_per_scene: tuple[int, int] = (25, 50)
    #: The pacing floor as a fraction of the variance a uniform spread over
    #: `words_per_scene` would give. Derived rather than set, because an
    #: independent constant can contradict the band it is judging — the
    #: previous 0.18 against a 30-45 band was unreachable by construction, and
    #: the gate failed every run for a defect the prose did not have.
    scene_length_cv_fraction: float = 0.70
    #: Set to pin the floor and ignore the derivation.
    min_scene_length_cv: float | None = None
    max_principal: int = 5
    max_recurring: int = 15
    max_minor: int = 40
    banned_phrases: tuple[str, ...] = ()
    protected_names: tuple[str, ...] = ()
    #: Confirmed false positives (`protected_names.allowlist.txt`), checked
    #: first, exactly as the blueprint's name check does (PRD 6.2.1). The
    #: script gate used to ignore it, so a name the bible check had cleared
    #: failed every chapter that said it and queued paid rewrites.
    allowed_names: tuple[str, ...] = ()
    require_cliffhangers: bool = True
    #: The plan's narration words per chapter. Not a config key: the runner
    #: fills it from its `DurationPlan`. Set, the duration gate judges each
    #: chapter against it rather than an equal share of the part's target, so
    #: a part that arc boundaries gave an extra chapter reports the gap
    #: without queuing rewrites of chapters that are already on length.
    chapter_words_target: int | None = None

    @property
    def pacing_floor(self) -> float:
        """The coefficient of variation scene lengths must reach.

        A uniform distribution over [lo, hi] has standard deviation
        (hi - lo)/sqrt(12) and mean (lo + hi)/2, so its CV is fixed by the band
        alone. Asking for a fraction of that reads as "use most of the range
        you were given", which is what the gate is actually for, and it stays
        satisfiable however the band is configured.
        """
        if self.min_scene_length_cv is not None:
            return self.min_scene_length_cv
        lo, hi = self.words_per_scene
        mean = (lo + hi) / 2
        if mean <= 0:
            return 0.0
        return ((hi - lo) / math.sqrt(12) / mean) * self.scene_length_cv_fraction


# ---------------------------------------------------------------------------
# text helpers
# ---------------------------------------------------------------------------


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD_RE.findall(text)]


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]


def normalise_name(text: str) -> str:
    """Fold a proper noun for comparison. PRD section 6.2.1.

    NFKD, casefold, strip diacritics, drop hyphens and apostrophes, collapse
    whitespace: "Tae-mun" folds to "taemun". Deliberately token-preserving
    otherwise, so matching can be done on whole token sequences rather than
    substrings — a generic word inside a protected phrase never matches on
    its own. Hyphens used to become a space, so "Taemun" was never found in
    "Tae-mun" (PRD 14.1: hyphenation variants of an entry match it).
    """
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    stripped = "".join(c for c in stripped if c not in _HYPHENS)
    return " ".join("".join(c for c in stripped if c not in _APOSTROPHES).casefold().split())


#: Hyphen-minus and the Unicode hyphens (U+2010, and U+2011, the no-break
#: one, which NFKD leaves alone). A dash is punctuation between words.
_HYPHENS = frozenset({"-", chr(0x2010), chr(0x2011)})
_HYPHEN_CLASS = "[" + "".join(sorted(_HYPHENS)) + "]"
_NAME_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
#: One written word: word characters, possibly joined by hyphens ("Tae-mun").
_WRITTEN_WORD_RE = re.compile(r"\w+(?:" + _HYPHEN_CLASS + r"\w+)*", re.UNICODE)
_HYPHEN_SPLIT_RE = re.compile(_HYPHEN_CLASS)
#: A possessive ending, dropped before matching: "Kael Ashborne's" is the name.
_POSSESSIVE_RE = re.compile("[" + "".join(sorted(_APOSTROPHES)) + r"]s\b", re.IGNORECASE)


class _NameKey(str):
    """A `name_key` that remembers how its entry was hyphenated.

    Equal to, and hashed as, the plain key ("qranger" for "Q-Ranger"), so
    every set, comparison and report is unchanged; `written` is the entry
    with each hyphen read as a space ("q ranger"). Folding drops hyphens
    (PRD 6.2.1), which would otherwise leave no trace of where they were —
    and then the listed spelling itself, "Q-Ranger" in a narration, read as
    a hyphenation variant joining a one-letter token, which the "F-rank" is
    not "Frank" rule throws out (`_names_in`). Carried on the value because
    every caller keys its entries with `name_key` and hands the set over.
    """

    written: str

    def __new__(cls, key: str, written: str) -> _NameKey:
        made = super().__new__(cls, key)
        made.written = written
        return made

    def __getnewargs__(self) -> tuple[str, str]:  # pickle and copy
        return str(self), self.written


def name_key(text: str) -> str:
    """A name, or a text to search for names, as bare word tokens.

    `normalise_name` and then every run of punctuation treated as a space, so
    "Kael Ashborne." and "Emberfall Saga: Rebirth" match their entries. The
    token list used to keep punctuation attached — "ashborne." is not
    "ashborne" — so a protected name followed by a full stop, a comma or a
    title's colon was never found, anywhere.

    A hyphenated text's key also carries its spelling with each hyphen a
    space (`_NameKey.written`), which `find_names` matches as the entry
    itself.
    """
    key = " ".join(_NAME_TOKEN_RE.findall(normalise_name(text)))
    if not any(c in _HYPHENS for c in text):
        return key
    spaced = "".join(" " if c in _HYPHENS else c for c in text)
    written = " ".join(_NAME_TOKEN_RE.findall(normalise_name(spaced)))
    return _NameKey(key, written) if written != key else key


def _written(entry: str) -> str:
    """`entry` as listed, each hyphen a space: `_NameKey.written`, or itself."""
    return getattr(entry, "written", entry)


@dataclass(frozen=True)
class _Token:
    """One searchable piece of a text: a word, or one part of a hyphenated one."""

    key: str
    #: Written with a capital, which folding throws away and `proper_nouns`
    #: needs. The piece's own first letter: "Ashborne-forged" keeps a
    #: lowercase "forged".
    capital: bool
    #: Joined to the token before it by a hyphen: "mun" in "Tae-mun".
    hyphened: bool


def _cased_tokens(text: str) -> list[_Token]:
    """`text` as `name_key` tokens, for `find_names`.

    A hyphenated word is kept as its pieces, each marked as joined to the one
    before, so the matcher can read it both ways: "Ashborne-forged" still
    names "Ashborne", and "Tae-mun" names "Taemun".
    """
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    stripped = "".join(c for c in stripped if c not in _APOSTROPHES)
    tokens: list[_Token] = []
    for word in _WRITTEN_WORD_RE.findall(stripped):
        for n, piece in enumerate(_HYPHEN_SPLIT_RE.split(word)):
            for m, key in enumerate(name_key(piece).split()):
                tokens.append(_Token(key, piece[:1].isupper(), n > 0 and m == 0))
    return tokens


_Index = tuple[dict[str, tuple[str, ...]], int]
_INDEXES: OrderedDict[int, tuple[frozenset[str], _Index]] = OrderedDict()
_INDEXES_LOCK = threading.Lock()
_MAX_INDEXES = 64


def _by_spelling(protected: frozenset[str]) -> _Index:
    """Each entry under its spelling with every space dropped, and the
    longest such spelling.

    That spelling is what the spacing variant (PRD 14.1) shares: "Tae Mun
    Varn", "Taemun Varn" and "Tae-mun Varn" are one entry.

    Cached by the set's identity, not its value: two equal sets can hold
    entries listed differently ("qranger" plain, or remembering "Q-Ranger",
    `_NameKey`), and a value cache handed one set the other's entries. Every
    caller builds its set once and searches many texts with it.
    """
    with _INDEXES_LOCK:
        cached = _INDEXES.get(id(protected))
        if cached is not None and cached[0] is protected:
            _INDEXES.move_to_end(id(protected))
            return cached[1]
    index: dict[str, list[str]] = {}
    for entry in sorted(protected):
        index.setdefault(entry.replace(" ", ""), []).append(entry)
    longest = max((len(k) for k in index), default=0)
    built = ({k: tuple(v) for k, v in index.items()}, longest)
    with _INDEXES_LOCK:
        # The set itself is held, so its id cannot be reused while cached.
        _INDEXES[id(protected)] = (protected, built)
        while len(_INDEXES) > _MAX_INDEXES:
            _INDEXES.popitem(last=False)
    return built


def _names_in(
    tokens: list[_Token],
    protected: frozenset[str],
    allowed_spellings: frozenset[str],
    *,
    proper_nouns: bool,
) -> list[str]:
    """Every entry a window of whole `tokens` spells, smallest window first.

    A window spells an entry in one of three ways:

    * as written, every hyphen a space ("Ashborne-forged" holds "ashborne",
      "Kael-Ashborne" is "kael ashborne");
    * with its hyphens dropped — the hyphenation variant ("Tae-mun Varn" is
      "taemun varn");
    * with its spaces dropped too — the spacing variant ("Tae Mun Varn").

    The last two join tokens, which is where a false positive could come
    from, so a window read either way may hold no one-letter token ("F-rank"
    is not "Frank"), and in running text the spacing variant needs every
    written word in it to start with a capital: "ash borne" in narration is
    two words, not "Ashborne". An allowlisted entry is cleared in each of
    its variants too.

    An entry listed with hyphens is matched as listed too, every hyphen a
    space (`_NameKey.written`): "Q-Ranger" is keyed "qranger", and "The
    Q-Ranger arrived." is that entry exactly, not a variant joining a
    one-letter token — which only an entry listed unhyphenated ("Frank")
    must refuse.
    """
    by_spelling, longest = _by_spelling(protected)
    found: list[tuple[int, int, str]] = []
    for i in range(len(tokens)):
        spelling = ""
        for j in range(i, len(tokens)):
            spelling += tokens[j].key
            if len(spelling) > longest:
                break
            entries = by_spelling.get(spelling)
            if not entries or spelling in allowed_spellings:
                continue
            window = tokens[i : j + 1]
            as_written = " ".join(t.key for t in window)
            dehyphened = "".join(
                t.key if n == 0 or t.hyphened else " " + t.key for n, t in enumerate(window)
            )
            for entry in entries:
                if entry != as_written and _written(entry) != as_written:
                    if any(len(t.key) < 2 for t in window):
                        continue
                    starts = [t for n, t in enumerate(window) if n == 0 or not t.hyphened]
                    spaced_apart = entry != dehyphened
                    if proper_nouns and spaced_apart and not all(t.capital for t in starts):
                        continue
                if proper_nouns and " " not in entry and not window[0].capital:
                    continue
                found.append((j - i + 1, i, entry))
    found.sort(key=lambda hit: (hit[0], hit[1]))
    hits: list[str] = []
    for _, _, entry in found:
        if entry not in hits:
            hits.append(entry)
    return hits


def find_names(
    text: str,
    protected: frozenset[str],
    allowed: frozenset[str] = frozenset(),
    *,
    proper_nouns: bool = False,
) -> list[str]:
    """Protected names in `text`, as whole normalised token sequences.

    The one matcher: the blueprint check (`ProtectedNames.find_in`) and the
    script gate both call it, so an allowlisted name cannot clear one and
    fail the other. `protected` and `allowed` are already `name_key`ed.
    Whole-sequence matching is the point: a substring match would fire on a
    generic word that happens to sit inside a protected title. Hyphenation
    and spacing variants of an entry match it — "Tae-mun Varn", "Taemun
    Varn" and "Tae Mun Varn" are one name (PRD 14.1, `_names_in`).

    The text is searched twice, as written and with possessive endings
    dropped, and the hits merged: "Kael Ashborne's blade" names "Kael
    Ashborne", and an entry that itself holds a possessive — "The Warden's
    Ember Codex", keyed `the wardens ember codex` — is still found where the
    text writes it. Dropping them from the text alone made every such entry
    unmatchable, in all three originality layers at once.

    `proper_nouns` is for running text — narration, image prompts,
    cliffhangers, the blueprint's prose fields (PRD 6.2.1): there a one-word
    entry matches only a word written with a capital, as a name is. Folded,
    a one-word character name that is also an ordinary word matched the
    lowercase noun ("slick with weed."). An entry of several words is
    specific enough to match in any case, and titles, the premise and
    blueprint names are matched in any case: Title Case says nothing, and an
    operator may type a premise in lower case.
    """
    if not protected:
        return []
    allowed_spellings = frozenset(a.replace(" ", "") for a in allowed)
    hits: list[str] = []
    for variant in (text, _POSSESSIVE_RE.sub("", text)):
        tokens = _cased_tokens(variant)
        for hit in _names_in(tokens, protected, allowed_spellings, proper_nouns=proper_nouns):
            if hit not in hits:
                hits.append(hit)
    return hits


def _ngrams(tokens: Sequence[str], n: int) -> Iterable[tuple[str, ...]]:
    for i in range(len(tokens) - n + 1):
        yield tuple(tokens[i : i + n])


#: The curated list of long-form tells, shipped with the package. Found
#: beside this module, so `validate` run from any directory checks it.
PACKAGED_BANNED_PHRASES = Path(__file__).parent / "config" / "banned_phrases.txt"


def load_banned_phrases(path: Path | str | None = None) -> tuple[str, ...]:
    """The banned-phrase list: `path` when given, the packaged list when not.

    A path that was given and is not a file is refused (`ConfigError`) — a
    typo in `--banned-phrases` or a preset's `banned_phrases_file` used to
    return nothing, which turned the gate off while it went on reporting
    `passed`. Only an absent path means the packaged list. One function for
    every command, so `generate` and `validate` cannot disagree about it.
    """
    target = Path(path) if path is not None and str(path).strip() else None
    if target is not None and not target.is_file():
        raise ConfigError(
            f"banned-phrases list not found at {target}. Fix the path, or leave "
            "it out to use the packaged list."
        )
    target = target or PACKAGED_BANNED_PHRASES
    # `utf-8-sig`, as every list is read: a byte-order mark kept on the first
    # line made its phrase one no narration could ever contain.
    return tuple(
        line.split("#")[0].strip()
        for line in target.read_text(encoding="utf-8-sig").splitlines()
        if line.split("#")[0].strip()
    )


# ---------------------------------------------------------------------------
# individual gates
# ---------------------------------------------------------------------------


def gate_repetition(script: Script, cfg: GateConfig) -> GateResult:
    """No n-gram may recur beyond the threshold across the whole narration.

    This gate matters more than its size suggests. Across 36,000 words a model
    reaches for the same atmospheric phrase dozens of times, and that is the
    single most reliable signal to a viewer that they are watching machine
    output.
    """
    per_chapter: dict[tuple[str, ...], list[str]] = {}
    counts: Counter[tuple[str, ...]] = Counter()
    total = 0

    for chapter in script.chapters:
        for scene in chapter.scenes:
            for gram in _ngrams(_words(scene.narration), cfg.ngram_size):
                counts[gram] += 1
                total += 1
                per_chapter.setdefault(gram, []).append(chapter.chapter_id)

    over = {g: c for g, c in counts.items() if c > cfg.max_ngram_repeats}
    repeated_instances = sum(c for c in counts.values() if c > 1)
    ratio = (repeated_instances / total) if total else 0.0

    # Only as many chapters as it takes to get each phrase under its limit,
    # most occurrences first. Every rewrite is told to ban the phrase, so one
    # chapter losing it is usually enough. A measured part had one 5-gram at
    # 4 against a limit of 3, spread over three chapters, and the gate queued
    # all three: a whole-chapter rewrite each, at $1.37, to remove one line.
    findings: list[Finding] = []
    for gram, count in sorted(over.items(), key=lambda kv: -kv[1]):
        excess = count - cfg.max_ngram_repeats
        # `most_common` is a stable sort, so ties stay in document order.
        for chapter_id, here in Counter(per_chapter[gram]).most_common():
            if excess <= 0:
                break
            findings.append(
                Finding(
                    f"5-gram {' '.join(gram)!r} appears {count}x "
                    f"(max {cfg.max_ngram_repeats}), {here} of them here",
                    chapter_id=chapter_id,
                )
            )
            excess -= here
    ratio_applies = total >= cfg.min_ngrams_for_ratio
    if ratio_applies and ratio > cfg.max_repetition_ratio:
        findings.append(
            Finding(f"repetition ratio {ratio:.3%} exceeds {cfg.max_repetition_ratio:.3%}")
        )
    # Below the floor the ratio rule is not judged, and says so: a pass on the
    # per-phrase rule alone must not read as a pass on both.
    not_judged: tuple[str, ...] = ()
    if not ratio_applies:
        not_judged = (
            f"the repetition ratio (max {cfg.max_repetition_ratio:.1%}) was not judged: "
            f"the sample is too small — {total:,} {cfg.ngram_size}-word phrases, and "
            f"the ratio means something only from {cfg.min_ngrams_for_ratio:,}",
        )

    return GateResult(
        name="repetition",
        severity=Severity.SOFT,
        passed=not findings,
        findings=findings,
        not_judged=not_judged,
        stats={
            "ratio": round(ratio, 5),
            "ratio_applied": ratio_applies,
            "total_ngrams": total,
            "over_threshold": len(over),
            "_phrases": [" ".join(g) for g in sorted(over, key=lambda g: -counts[g])][:20],
        },
    )


def gate_banned_phrases(script: Script, cfg: GateConfig) -> GateResult:
    """Matches against the curated list of long-form AI tells, word for word.

    On whole words: both sides are tokenised and padded, so a phrase matches
    only as a sequence of complete words. A raw substring test matched
    across word boundaries — "the bandit was at that moment" read as "it was
    at that moment", "absent shivers downriver" as "sent shivers down" — and
    each false hit queued a paid rewrite told to avoid words the prose never
    used.
    """
    findings: list[Finding] = []
    hits: Counter[str] = Counter()
    needles = [(p, " ".join(_words(p))) for p in cfg.banned_phrases]

    for chapter in script.chapters:
        for scene in chapter.scenes:
            haystack = f" {' '.join(_words(scene.narration))} "
            for phrase, needle in needles:
                if needle and f" {needle} " in haystack:
                    hits[phrase] += 1
                    findings.append(
                        Finding(
                            f"banned phrase {phrase!r}",
                            chapter_id=chapter.chapter_id,
                            scene_id=scene.scene_id,
                        )
                    )

    return GateResult(
        name="banned_phrases",
        severity=Severity.SOFT,
        passed=not findings,
        findings=findings,
        stats={"hits": sum(hits.values()), "_phrases": list(hits)},
    )


def gate_name_collision(script: Script, cfg: GateConfig) -> GateResult:
    """Proper nouns in the assembled script against the protected-names list.

    Catches names the model introduces mid-story that never appeared in the
    bible, which the pass-1a gate could not have seen. Every text of the
    script that reaches a viewer or an image model is read (PRD 6.8 gate 3):
    the title, each chapter's title and cliffhanger — title cards, PRD 9.3 —
    each scene's narration and image prompt, and the cast. It read only the
    narration and the cast, so a protected title in a chapter heading went
    onto a title card with both `generate` and `validate` passing it.

    A title or cliffhanger finding names no `chapter_id`: both are copied
    from the chapter plan, so a prose rewrite cannot change them, and a
    finding that queued one would buy a chapter to fix nothing. An image
    prompt is written by the prose pass, so it names its chapter.

    `cfg.allowed_names` is honoured through the same matcher as the
    blueprint check (`find_names`). With no list at all this returns a pass
    with `checked: 0`; `run_gates` leaves such a gate out of the report and
    lists it under `not_run` instead.
    """
    if not cfg.protected_names:
        return GateResult(
            name="name_collision",
            severity=Severity.SOFT,
            passed=True,
            stats={"checked": 0},
        )

    protected = frozenset(n for n in (name_key(p) for p in cfg.protected_names) if n)
    allowed = frozenset(n for n in (name_key(a) for a in cfg.allowed_names) if n)
    findings: list[Finding] = []
    hits: set[str] = set()

    def scan(text: str | None, where: str, *, prose: bool = False, **at) -> None:
        # Running text is held to proper nouns (`find_names`); titles are not.
        for name in find_names(text or "", protected, allowed, proper_nouns=prose):
            hits.add(name)
            findings.append(Finding(f"protected name {name!r} in {where}", **at))

    scan(script.title, "the script title")
    for chapter in script.chapters:
        scan(chapter.title, f"the title of {chapter.chapter_id}")
        for scene in chapter.scenes:
            at = {"chapter_id": chapter.chapter_id, "scene_id": scene.scene_id}
            scan(scene.narration, "narration", prose=True, **at)
            scan(scene.image_prompt, "the image prompt", prose=True, **at)
        scan(chapter.cliffhanger, f"the cliffhanger of {chapter.chapter_id}", prose=True)

    # A cast name is the whole entry, in any of its spellings: "Tae Mun Varn"
    # is the entry "Taemun Varn" (PRD 14.1), as `find_names` reads it.
    by_spelling, _ = _by_spelling(protected)
    allowed_spellings = {a.replace(" ", "") for a in allowed}
    for character in script.characters:
        spelling = name_key(character.name).replace(" ", "")
        names = by_spelling.get(spelling, ())
        if names and spelling not in allowed_spellings:
            hits.update(names)
            findings.append(Finding(f"cast member {character.name!r} is a protected name"))

    return GateResult(
        name="name_collision",
        severity=Severity.SOFT,
        passed=not findings,
        findings=findings,
        stats={"checked": len(protected), "_phrases": sorted(hits)},
    )


#: The most chapters one gate round rewrites for a severe opener skew (gate 7,
#: above `sentence_opener_regen_share`). A skew that severe is a habit spread
#: over the whole part, so no single chapter fixes it, and each rewrite is a
#: whole chapter — the costliest call there is ($1.45 measured). Three is a
#: little over half the five-chapter parts of the measured runs: enough to
#: move the share a long way in one round, never the whole part at once. The
#: next round measures again and picks again, and the run's regeneration
#: budget (PRD 6.8) bounds the total as it bounds every other gate's.
MAX_OPENER_REWRITES = 3


def gate_sentence_openers(script: Script, cfg: GateConfig) -> GateResult:
    """No single sentence-initial word may dominate the prose. PRD 6.8 gate 7.

    Above `max_sentence_opener_share` it fails as a warning, with a finding
    per opener that names no chapter — every rewrite of the round hears it.
    Above `sentence_opener_regen_share` ("regenerate above 10%") the dominant
    opener is also addressed to the chapters using it most (`_opener_rewrites`),
    which is what queues a rewrite: the stat alone was once all there was, and
    nothing read it, so a severe skew was never repaired.
    """
    openers: Counter[str] = Counter()
    by_chapter: dict[str, Counter[str]] = {}
    for chapter in script.chapters:
        here = by_chapter.setdefault(chapter.chapter_id, Counter())
        for scene in chapter.scenes:
            for sentence in _sentences(scene.narration):
                first = _words(sentence)[:1]
                if first:
                    openers[first[0]] += 1
                    here[first[0]] += 1

    total = sum(openers.values())
    floor = cfg.min_sentences_for_opener_gate
    if total < floor:
        return GateResult(
            name="sentence_openers",
            severity=Severity.SOFT,
            passed=True,
            stats={"sentences": total, "skipped": "sample too small"},
            not_judged=(
                f"the share of any one opening word (max "
                f"{cfg.max_sentence_opener_share:.0%}) was not judged: the sample is "
                f"too small — {total:,} sentences, and the share means something only "
                f"from {floor:,}",
            ),
        )

    findings: list[Finding] = []
    worst_share = 0.0

    for word, count in openers.most_common(5):
        share = count / total if total else 0.0
        worst_share = max(worst_share, share)
        if share > cfg.max_sentence_opener_share:
            findings.append(
                Finding(f"{share:.1%} of sentences open with {word!r} ({count} of {total})")
            )
    if worst_share > cfg.sentence_opener_regen_share:
        # Right after the dominant opener's own finding, so a target's
        # instructions name it before the other openers.
        word, count = openers.most_common(1)[0]
        findings[1:1] = _opener_rewrites(word, count, total, by_chapter, cfg)

    return GateResult(
        name="sentence_openers",
        severity=Severity.SOFT,
        passed=not findings,
        findings=findings,
        stats={
            "worst_share": round(worst_share, 4),
            "sentences": total,
            # Only a severe skew justifies paying to regenerate, and then the
            # findings name the chapters to rewrite (`_opener_rewrites`).
            "regenerate": worst_share > cfg.sentence_opener_regen_share,
        },
    )


def _opener_rewrites(
    word: str,
    count: int,
    total: int,
    by_chapter: Mapping[str, Counter[str]],
    cfg: GateConfig,
) -> list[Finding]:
    """The dominant opener, addressed to the chapters a rewrite should vary.

    The chapters using it most, most uses first (ties in document order), only
    as many as it takes to bring the share down to the regeneration line —
    counting each rewrite as bringing its chapter to the allowed share, which
    is what it is asked to do — and never more than `MAX_OPENER_REWRITES`.
    The repetition gate picks its chapters the same way, for the same reason:
    a rewrite each, at a chapter's price, for no more than the fix needs.

    Each finding reports the chapter's own share in the gate's usual words;
    its `instruction` tells the rewrite which word to open fewer sentences
    with.
    """
    excess = count - math.floor(cfg.sentence_opener_regen_share * total)
    ranked = sorted(
        ((chapter_id, used[word]) for chapter_id, used in by_chapter.items() if used[word]),
        key=lambda pair: -pair[1],
    )
    out: list[Finding] = []
    for chapter_id, here in ranked:
        if excess <= 0 or len(out) >= MAX_OPENER_REWRITES:
            break
        sentences = sum(by_chapter[chapter_id].values())
        relief = here - math.floor(cfg.max_sentence_opener_share * sentences)
        if relief <= 0:
            continue  # already within the allowed share; a rewrite buys nothing
        out.append(
            Finding(
                f"{here / sentences:.1%} of sentences open with {word!r} "
                f"({here} of {sentences})",
                chapter_id=chapter_id,
                instruction=(
                    f"{here} of this chapter's {sentences} sentences open with {word!r}, "
                    f"and across the script {count / total:.1%} do (the limit is "
                    f"{cfg.max_sentence_opener_share:.0%}). Open far fewer sentences "
                    f"with {word!r}: vary how they begin — an action, a detail, a "
                    "place, a sound, a line of speech — without changing what happens"
                ),
            )
        )
        excess -= relief
    return out


def gate_pacing_variance(script: Script, cfg: GateConfig) -> GateResult:
    """Uniform scene lengths read as metronomic over hours."""
    lengths = [s.word_count for s in script.scenes]
    if len(lengths) < 2:
        return GateResult("pacing_variance", Severity.SOFT, True, stats={"cv": 0.0})

    mean = statistics.fmean(lengths)
    cv = (statistics.pstdev(lengths) / mean) if mean else 0.0
    floor = cfg.pacing_floor
    passed = cv >= floor

    return GateResult(
        name="pacing_variance",
        severity=Severity.SOFT,
        passed=passed,
        findings=(
            []
            if passed
            else [
                Finding(
                    f"scene-length coefficient of variation {cv:.3f} is below "
                    f"{floor:.3f}; pacing is metronomic. Scenes average "
                    f"{mean:.0f} words against a {cfg.words_per_scene[0]}-"
                    f"{cfg.words_per_scene[1]} band"
                )
            ]
        ),
        stats={
            "cv": round(cv, 4),
            "floor": round(floor, 4),
            "mean_words": round(mean, 1),
        },
    )


def gate_duration(script: Script, cfg: GateConfig) -> GateResult:
    """Word count must project to the narration the request planned for.

    The target is `target_duration_s - assembly_overhead_s` (PRD 3.4): the
    request, less what assembly adds. Both are inputs that nothing downstream
    re-derives. It used to be `estimated_narration_s`, which the bundle writer
    and `validate` recompute *from the prose* — so the gate compared the script
    with itself, reported a delta of 0.0 on every run ever made, and passed a
    part that would have rendered 27% short of the hour it was asked for.
    """
    from mnp_story.duration import narration_seconds

    target = max(script.plan.target_duration_s - script.plan.assembly_overhead_s, 0.0)
    actual = narration_seconds(script.total_words, script.plan.words_per_minute)
    delta = (actual - target) / target if target else 0.0
    passed = abs(delta) <= cfg.duration_tolerance

    findings: list[Finding] = []
    if not passed:
        direction = "long" if delta > 0 else "short"
        # Point regeneration at the chapters furthest from their share. The
        # planned chapter length when known: arc boundaries and the outline's
        # chapter-count tolerance move a part's chapter count by design, and
        # dividing the target by the actual count flagged every on-length
        # chapter for a rewrite that cannot change how many there are.
        share = (
            narration_seconds(cfg.chapter_words_target, script.plan.words_per_minute)
            if cfg.chapter_words_target
            else target / len(script.chapters)
        )
        off_share: list[Finding] = []
        for chapter in script.chapters:
            chapter_s = narration_seconds(chapter.word_count, script.plan.words_per_minute)
            if abs(chapter_s - share) / share > cfg.duration_tolerance * 2:
                off_share.append(
                    Finding(
                        f"chapter projects to {chapter_s:.0f}s against a {share:.0f}s share",
                        chapter_id=chapter.chapter_id,
                    )
                )
        cause = (
            ""
            if off_share or not cfg.chapter_words_target
            else f"; every chapter is near its planned length, so the gap is "
            f"the chapter count ({len(script.chapters)}), which a rewrite "
            "cannot change"
        )
        findings.append(
            Finding(
                f"narration projects to {actual:.0f}s against a target of "
                f"{target:.0f}s ({delta:+.1%}) — too {direction}{cause}"
            )
        )
        findings.extend(off_share)

    return GateResult(
        name="duration",
        severity=Severity.SOFT,
        passed=passed,
        findings=findings,
        stats={
            "target_s": round(target, 1),
            "actual_s": round(actual, 1),
            "delta": round(delta, 4),
        },
    )


def gate_cliffhangers(
    script: Script, cfg: GateConfig, *, story_continues: bool = False
) -> GateResult:
    """Every chapter but the story's last must end on a hook.

    The story's last, not the bundle's (PRD 3.4): a part that the story
    continues past ends on a cliffhanger too, because that hook is what
    carries a viewer from one video into the next. `story_continues` says
    this script is such a part. Without it every part bundle exempted its
    own last chapter, and a hand edit that deleted part one's closing hook
    validated clean.
    """
    if not cfg.require_cliffhangers:
        return GateResult("cliffhangers", Severity.SOFT, True)

    judged = script.chapters if story_continues else script.chapters[:-1]
    findings = [
        Finding("chapter has no cliffhanger", chapter_id=chapter.chapter_id)
        for chapter in judged
        if not (chapter.cliffhanger or "").strip()
    ]
    return GateResult(
        name="cliffhangers",
        severity=Severity.SOFT,
        passed=not findings,
        findings=findings,
        stats={
            "with_cliffhanger": len(judged) - len(findings),
            # Whether this script's last chapter was exempt — true only when
            # it is the story's last. A report that says "every chapter but
            # the last" needs to know which it was.
            "last_exempt": not story_continues,
        },
    )


#: The tiers from the top, each demoting into the next.
TIER_ORDER = ("principal", "recurring", "minor")


def tier_caps(cfg: GateConfig) -> dict[str, int]:
    return {
        "principal": cfg.max_principal,
        "recurring": cfg.max_recurring,
        "minor": cfg.max_minor,
    }


def plan_demotions(
    cast: Sequence, scenes: Mapping[str, int], cfg: GateConfig
) -> list[CastDemotion]:
    """Which cast members to move down a tier so each tier fits its cap.

    PRD 6.8 gate 10. `cast` is the story's characters in blueprint order —
    anything with `character_id`, `name`, `tier` and `role` — and `scenes`
    how many scenes each appears in (`characters_in_scene`) across the story
    written so far. Tiers are taken from the top: in a tier over its cap the
    most-seen keep their place up to the cap, and the rest move down one —
    principal to recurring, recurring to minor — ties going to whoever the
    blueprint lists first. A principal moved down joins the recurring tier
    before it is counted, so the cascade can take it a second step; each
    character is reported once, from its first tier to its last.

    **The protagonist is never demoted** — the story is about them — and
    counts against the principal cap all the same. The minor tier has
    nowhere to go, so a cast still over that cap stays a warning.

    Deterministic and offline: scene counts are exact in code, and the tier
    is a story fact production reads (PRD 8.2), not a model's call.
    """
    order = {c.character_id: i for i, c in enumerate(cast)}
    tiers = {c.character_id: c.tier for c in cast}
    first = dict(tiers)
    caps = tier_caps(cfg)
    capped_at: dict[str, int] = {}
    for step, tier in enumerate(TIER_ORDER[:-1]):
        members = [c for c in cast if tiers[c.character_id] == tier]
        if len(members) <= caps[tier]:
            continue
        kept = [c for c in members if c.role == "protagonist"]
        rest = sorted(
            (c for c in members if c.role != "protagonist"),
            key=lambda c: (-scenes.get(c.character_id, 0), order[c.character_id]),
        )
        for character in rest[max(caps[tier] - len(kept), 0) :]:
            tiers[character.character_id] = TIER_ORDER[step + 1]
            capped_at.setdefault(character.character_id, caps[tier])
    return [
        CastDemotion(
            character_id=c.character_id,
            name=c.name,
            from_tier=first[c.character_id],
            to_tier=tiers[c.character_id],
            scenes=scenes.get(c.character_id, 0),
            cap=capped_at[c.character_id],
        )
        for c in cast
        if tiers[c.character_id] != first[c.character_id]
    ]


#: The share of the scenes counted at which a character earns each tier
#: above minor (PRD 6.8 gate 10, 8.2). The PRD sizes the tiers by screen
#: time — a principal is "on screen for hundreds of scenes", a recurring
#: character for "dozens", a minor one for "a handful" — and a three-hour
#: part holds 720 scenes (§3.4). Dozens of 720 is about 5% (36); hundreds is
#: about 25% (180). Kept as shares, not counts, so a two-hour part and a
#: nine-hour story in parts are judged alike, and so the threshold moves
#: with the scenes written so far as a story is bought part by part.
PROMOTION_SHARE: dict[str, float] = {"principal": 0.25, "recurring": 0.05}

#: How many times the scenes of the least-seen member of a tier at its cap a
#: candidate must have to take that member's place. Demotion keeps the most
#: seen of a tier over its cap; promotion is its mirror across a tier
#: boundary, but with a margin: two characters of nearly equal screen time
#: would otherwise swap tiers back and forth from one part to the next as
#: the counts drift, and every swap changes what production draws — while
#: a delivered part keeps the tiers it was drawn with.
DISPLACE_FACTOR = 2


def plan_promotions(
    cast: Sequence, scenes: Mapping[str, int], total_scenes: int, cfg: GateConfig
) -> tuple[list[CastPromotion], list[CastDemotion]]:
    """Which cast members to move up a tier, by their share of the scenes.

    PRD 6.8 gate 10, the mirror of `plan_demotions`, and run after it on the
    tiers it leaves. `cast` is the story's characters in blueprint order,
    `scenes` how many scenes each appears in (`characters_in_scene`) and
    `total_scenes` how many were counted. A character below the top tier
    seen in at least `PROMOTION_SHARE` of the scenes for the tier above
    moves up into it — the most seen first, ties to whoever the blueprint
    lists first — while that tier has room under its cap. A tier at its cap
    takes one in only in place of its least-seen member (ties: the last the
    blueprint lists), and only when the candidate is seen more than
    `DISPLACE_FACTOR` times as often; that member moves down one tier, so
    the counts stay as they were. So promotion never puts a tier over its
    cap, and one already over it is never made fuller.

    **The protagonist never moves**: never promoted, never displaced. A
    character can climb two tiers, and each is reported once, from its
    first tier to its last: promotions as `CastPromotion`, the members they
    displaced as `CastDemotion` with `displaced_by`. Deterministic and
    offline, like the demotion.
    """
    if total_scenes <= 0:
        return [], []
    order = {c.character_id: i for i, c in enumerate(cast)}
    tiers = {c.character_id: c.tier for c in cast}
    first = dict(tiers)
    caps = tier_caps(cfg)
    displaced_by: dict[str, str] = {}
    capped_at: dict[str, int] = {}

    def seen(c) -> int:
        return scenes.get(c.character_id, 0)

    # Each step moves a character up into room, which no step undoes, or
    # swaps one for a member seen less than half as often, which raises the
    # tier's scenes; so this ends long before the bound, which is a guard.
    for _ in range(len(cast) * len(cast) * len(TIER_ORDER) + 1):
        moved = False
        for upper, lower in pairwise(TIER_ORDER):
            floor = PROMOTION_SHARE[upper] * total_scenes
            candidates = sorted(
                (
                    c
                    for c in cast
                    if tiers[c.character_id] == lower
                    and c.role != "protagonist"
                    and seen(c) > 0
                    and seen(c) >= floor
                ),
                key=lambda c: (-seen(c), order[c.character_id]),
            )
            if not candidates:
                continue
            best = candidates[0]
            members = [c for c in cast if tiers[c.character_id] == upper]
            if len(members) < caps[upper]:
                tiers[best.character_id] = upper
                moved = True
                break
            rivals = [c for c in members if c.role != "protagonist"]
            if not rivals:
                continue
            weakest = min(rivals, key=lambda c: (seen(c), -order[c.character_id]))
            if seen(best) > DISPLACE_FACTOR * seen(weakest):
                tiers[best.character_id] = upper
                tiers[weakest.character_id] = lower
                displaced_by[weakest.character_id] = best.character_id
                capped_at[weakest.character_id] = caps[upper]
                moved = True
                break
        if not moved:
            break

    def rank(tier: str) -> int:
        return TIER_ORDER.index(tier)

    went_down = {
        c.character_id
        for c in cast
        if rank(tiers[c.character_id]) > rank(first[c.character_id])
    }
    promotions = [
        CastPromotion(
            character_id=c.character_id,
            name=c.name,
            from_tier=first[c.character_id],
            to_tier=tiers[c.character_id],
            scenes=seen(c),
            of_scenes=total_scenes,
            share=PROMOTION_SHARE[tiers[c.character_id]],
            cap=caps[tiers[c.character_id]],
            displaced=[
                d
                for d in (x.character_id for x in cast)
                if displaced_by.get(d) == c.character_id and d in went_down
            ],
        )
        for c in cast
        if rank(tiers[c.character_id]) < rank(first[c.character_id])
    ]
    demotions = [
        CastDemotion(
            character_id=c.character_id,
            name=c.name,
            from_tier=first[c.character_id],
            to_tier=tiers[c.character_id],
            scenes=seen(c),
            cap=capped_at[c.character_id],
            displaced_by=displaced_by[c.character_id],
        )
        for c in cast
        if c.character_id in went_down
    ]
    return promotions, demotions


def promotable(script: Script, cfg: GateConfig) -> list[CastPromotion]:
    """The promotions `plan_promotions` would make on this bundle's own
    scene counts — what `validate` reports, and never applies (PRD 6.8 gate
    10): re-deriving a tier would change what production draws behind the
    operator's back, and `generate` counts the whole story written so far,
    which one bundle cannot see."""
    counts = Counter(
        cid for c in script.chapters for s in c.scenes for cid in s.characters_in_scene
    )
    total = sum(len(c.scenes) for c in script.chapters)
    promotions, _ = plan_promotions(script.characters, counts, total, cfg)
    return promotions


#: How production draws each tier (PRD 8.2), for a demotion's warning.
_DRAWN_AS = {
    "recurring": "from one bust reference sheet, with no full-body sheet",
    "minor": "with no reference sheet at all, described in each image prompt instead",
}

#: ... and for a promotion's: the principal's set, and consistency QA.
_DRAWN_UP_AS = {
    "principal": "from a bust and a full-body reference sheet, every image of them "
    "conditioned on both",
    "recurring": _DRAWN_AS["recurring"],
}


def describe_promotion(
    promotion: CastPromotion, *, names: Mapping[str, str] | None = None
) -> str:
    """One promotion as the run's warning says it, production's side included.
    `names` turns a displaced member's id into its name."""
    names = names or {}
    share = promotion.scenes / promotion.of_scenes if promotion.of_scenes else 0.0
    room = (
        f"in place of {', '.join(names.get(d, d) for d in promotion.displaced)}, "
        f"the {promotion.to_tier} tier being at its cap of {promotion.cap}"
        if promotion.displaced
        else f"within the {promotion.to_tier} cap of {promotion.cap}"
    )
    return (
        f"cast: {promotion.name} promoted from {promotion.from_tier} to "
        f"{promotion.to_tier} — {promotion.scenes} of {promotion.of_scenes} scene(s) "
        f"({share:.0%}), at least the {promotion.share:.0%} a {promotion.to_tier} "
        f"character is seen in, {room}; production draws a {promotion.to_tier} "
        f"character {_DRAWN_UP_AS[promotion.to_tier]}"
    )


def describe_demotion(demotion: CastDemotion, *, names: Mapping[str, str] | None = None) -> str:
    """One demotion as the run's warning says it, production's side included.
    `names` turns the id of whoever displaced it into a name."""
    names = names or {}
    if demotion.displaced_by is not None:
        return (
            f"cast: {demotion.name} demoted from {demotion.from_tier} to "
            f"{demotion.to_tier} — {demotion.scenes} scene(s), the least seen of a "
            f"tier at its cap of {demotion.cap}, in favour of "
            f"{names.get(demotion.displaced_by, demotion.displaced_by)}, seen more "
            f"than {DISPLACE_FACTOR} times as often; production draws a "
            f"{demotion.to_tier} character {_DRAWN_AS[demotion.to_tier]}"
        )
    return (
        f"cast: {demotion.name} demoted from {demotion.from_tier} to "
        f"{demotion.to_tier} — {demotion.scenes} scene(s), among the least seen "
        f"of a tier over its cap of {demotion.cap}; production draws a "
        f"{demotion.to_tier} character {_DRAWN_AS[demotion.to_tier]}"
    )


def gate_cast_discipline(script: Script, cfg: GateConfig) -> GateResult:
    """Tier populations must stay within their caps.

    Counted, never changed, here: `generate` demotes the least-seen members
    of a tier over its cap before it writes the bundle (`plan_demotions`)
    and promotes the most-seen into a tier with room (`plan_promotions`),
    and `validate` only reports (`promotable`), since re-deriving a tier
    would change what production draws behind the operator's back. A
    character a promotion is due for is not a failure of this gate: a cast
    within its caps passes, and the verdict is never moved by it.
    """
    counts = Counter(c.tier for c in script.characters)
    caps = tier_caps(cfg)
    findings = [
        Finding(f"{counts[tier]} {tier} characters exceeds the cap of {cap}")
        for tier, cap in caps.items()
        if counts[tier] > cap
    ]
    return GateResult(
        name="cast_discipline",
        severity=Severity.SOFT,
        passed=not findings,
        findings=findings,
        stats={tier: counts[tier] for tier in caps},
    )


def gate_escalation(
    script: Script,
    cfg: GateConfig,
    *,
    tier_ladder: Sequence[str],
    chapter_tiers: dict[str, str],
    arc_of_chapter: dict[str, str] | None = None,
    expected_end_tier: str | None = None,
    expected_end_arc: str | None = None,
    opening_tier: str | None = None,
    planned_crossings: dict[str, tuple[str, str]] | None = None,
) -> GateResult:
    """Protagonist tier must never regress and must climb once per arc.

    STRUCTURAL. `chapter_tiers` comes from the per-chapter ledger snapshots —
    the record of what the prose actually established — so this gate checks
    the story that was written, not the story that was planned.

    `expected_end_tier` is the `tier_end` of the last arc this script covers:
    the outline's final tier for a whole story, a part's own last arc for an
    earlier part (PRD 6.8 gate 1). The check existed and was never fed, so a
    run whose final arc planned a crossing and recorded none still passed.

    `opening_tier` is the first arc's `tier_start`: the baseline for an arc
    with no chapter recorded before it. Without it the story's opening arc,
    if it had one chapter, was never measured; that arc is listed under
    `unmeasured_arcs` rather than passed.

    `planned_crossings` is the cross-check against the chapter plans — "plan
    and prose agree" (PRD 6.8 gate 1): chapter id to `(planned tier before
    it, tier_at_chapter)`. Agreement is judged as the runner judges a missed
    crossing (`runner._missed_crossing`): where the plan climbs a rung in a
    chapter, the record must rise in that chapter, or already stand at the
    planned rung. Prose a rung early, or a partial climb, is the prose's call
    and agrees; prose that stays flat through a planned crossing does not —
    the runner warned about it and rewrote once, and the gate passed it
    whenever a later chapter caught up.
    """
    index = {tier: i for i, tier in enumerate(tier_ladder)}
    findings: list[Finding] = []
    series: list[tuple[str, int]] = []
    unmeasured: list[str] = []

    for chapter in script.chapters:
        tier = chapter_tiers.get(chapter.chapter_id)
        if tier is None:
            findings.append(Finding("no ledger tier recorded", chapter_id=chapter.chapter_id))
            continue
        if tier not in index:
            findings.append(
                Finding(
                    f"tier {tier!r} is not on the ladder {list(tier_ladder)}",
                    chapter_id=chapter.chapter_id,
                )
            )
            continue
        series.append((chapter.chapter_id, index[tier]))

    for (prev_id, prev), (curr_id, curr) in pairwise(series):
        if curr < prev:
            findings.append(
                Finding(
                    f"tier regresses from {tier_ladder[prev]} in {prev_id} to "
                    f"{tier_ladder[curr]}",
                    chapter_id=curr_id,
                )
            )

    if arc_of_chapter:
        # Each arc is measured from the tier the story held going into it —
        # the chapter just before its first — not from its own first chapter.
        # That baseline made a one-chapter arc impossible to fail, which is
        # how a measured run's final arc planned a crossing, recorded none,
        # and passed; and it called an arc flat whose climb landed in its
        # first chapter. Taken from `chapter_tiers`, which holds earlier
        # parts too, so a part's opening arc is measured against the last one.
        story_order = sorted(chapter_tiers, key=_chapter_number)
        by_arc: dict[str, list[tuple[str, int]]] = {}
        for chapter_id, rank in series:
            arc = arc_of_chapter.get(chapter_id)
            if arc:
                by_arc.setdefault(arc, []).append((chapter_id, rank))
        for arc, members in by_arc.items():
            baseline = _rank_before(members[0][0], story_order, chapter_tiers, index)
            if baseline is None:
                baseline = index.get(opening_tier or "")
            if baseline is None:
                if len(members) < 2:
                    unmeasured.append(arc)  # opening chapter, alone in its arc
                    continue
                baseline = members[0][1]
            if members[-1][1] <= baseline:
                findings.append(Finding(f"arc {arc} ends at the tier it opened on"))

    if expected_end_tier and series:
        final = tier_ladder[series[-1][1]]
        if final != expected_end_tier:
            findings.append(
                Finding(
                    f"ends at tier {final!r} but the outline plans "
                    f"{expected_end_arc or 'its last arc'} to end at "
                    f"{expected_end_tier!r}",
                    chapter_id=series[-1][0],
                )
            )

    crossings_checked = 0
    if planned_crossings:
        story_order = sorted(chapter_tiers, key=_chapter_number)
        for chapter_id, rank in series:
            planned_before, planned = planned_crossings.get(chapter_id, ("", ""))
            if planned not in index or planned_before not in index:
                continue
            target = index[planned]
            if target <= index[planned_before]:
                continue  # the plan does not cross here
            crossings_checked += 1
            before = _rank_before(chapter_id, story_order, chapter_tiers, index)
            if before is None:
                before = index[planned_before]
            if rank < target and rank <= before:
                findings.append(
                    Finding(
                        f"the plan crosses from {planned_before} to {planned} "
                        f"here, but the prose never rises: the record still "
                        f"reads {tier_ladder[rank]}",
                        chapter_id=chapter_id,
                    )
                )

    return GateResult(
        name="escalation",
        severity=Severity.STRUCTURAL,
        passed=not findings,
        findings=findings,
        stats={
            "start": tier_ladder[series[0][1]] if series else "",
            "end": tier_ladder[series[-1][1]] if series else "",
            "expected_end": expected_end_tier or "",
            "unmeasured_arcs": unmeasured,
            # Whether the climb in each arc was checked at all: it needs to
            # know each chapter's arc, which comes from the chapter plans,
            # and without them this gate passes on non-regression alone. A
            # reader of the report cannot otherwise tell the two passes apart.
            "per_arc_checked": bool(arc_of_chapter),
            # Likewise the plan cross-check: it needs the chapter plans.
            "plan_checked": bool(planned_crossings),
            "planned_crossings": crossings_checked,
        },
    )


def _chapter_number(chapter_id: str) -> tuple[int, str]:
    """Story order for `ch_NN` ids: numeric, so `ch_10` follows `ch_09`."""
    digits = re.sub(r"\D", "", chapter_id)
    return (int(digits) if digits else -1, chapter_id)


def _rank_before(
    chapter_id: str,
    story_order: list[str],
    chapter_tiers: dict[str, str],
    index: dict[str, int],
) -> int | None:
    """Ladder rank recorded for the chapter just before `chapter_id`, if any."""
    position = story_order.index(chapter_id)
    for earlier in reversed(story_order[:position]):
        if chapter_tiers[earlier] in index:
            return index[chapter_tiers[earlier]]
    return None


def gate_thread_closure(
    script: Script,
    cfg: GateConfig,
    *,
    threads: Sequence[dict],
    arc_order: Sequence[str] = (),
    arcs_in_scope: Sequence[str] = (),
    story_scene_ids: Sequence[str] = (),
) -> GateResult:
    """Every registered thread due by now must be resolved in the prose.

    STRUCTURAL. Closure evidence comes from the ledger, which is extracted
    from the generated chapter text and may only mark a thread closed together
    with a `resolved_by_scene_id`. Checking the outline's own `threads_closed`
    would be checking the plan against itself: the model can declare a thread
    resolved and never write the resolution.

    `arcs_in_scope` narrows "due by now" to one part of a multi-part story. A
    part is a video, and a question the story deliberately holds open until
    part three is not a defect in part one — failing it there would make every
    part but the last unshippable by construction. With no scope given, every
    thread is due, which is the single-part case and the old behaviour.

    `story_scene_ids` is where a closure may legitimately live. A thread
    answered in part one stays answered in part two, and the scene proving it
    is in part one's script — checking the citation against only the part on
    the page calls every earlier closure dangling.
    """
    scene_ids = set(story_scene_ids) or {s.scene_id for s in script.scenes}
    arc_rank = {arc: i for i, arc in enumerate(arc_order)}
    in_scope = {a for a in arcs_in_scope}
    last_in_scope = max((arc_rank[a] for a in in_scope if a in arc_rank), default=None)
    findings: list[Finding] = []
    closed = 0
    deferred = 0
    unregistered_open = 0

    for thread in threads:
        tid = thread.get("thread_id", "<unnamed>")
        status = thread.get("status")
        resolved_scene = thread.get("resolved_by_scene_id")
        resolved_chapter = thread.get("resolved_in_chapter")
        deadline = thread.get("must_close_by_arc")

        # Not yet owed to the viewer: its deadline falls in a later part.
        if (
            status != "closed"
            and last_in_scope is not None
            and deadline in arc_rank
            and arc_rank[deadline] > last_in_scope
        ):
            deferred += 1
            continue

        # Never owed to anyone. The outline registry is the story's contract;
        # a question the extraction pass raised in passing and left open is
        # ordinary storytelling, especially for a blueprint with no scripted
        # ending. Counting it as a structural failure fires the gate on prose
        # that did nothing wrong.
        if status != "closed" and not thread.get("registered", True):
            unregistered_open += 1
            continue

        if status != "closed":
            findings.append(Finding(f"thread {tid!r} is still {status!r}"))
            continue
        if not resolved_scene:
            findings.append(Finding(f"thread {tid!r} is marked closed with no resolving scene"))
            continue
        if resolved_scene not in scene_ids:
            findings.append(
                Finding(
                    f"thread {tid!r} cites resolving scene {resolved_scene!r}, "
                    "which is not in the script"
                )
            )
            continue

        if deadline and arc_rank and resolved_chapter:
            resolved_arc = thread.get("resolved_in_arc")
            late = (
                resolved_arc in arc_rank
                and deadline in arc_rank
                and arc_rank[resolved_arc] > arc_rank[deadline]
            )
            if late:
                findings.append(
                    Finding(
                        f"thread {tid!r} resolves in {resolved_arc} but was due by {deadline}",
                        chapter_id=resolved_chapter,
                    )
                )
                continue
        closed += 1

    return GateResult(
        name="thread_closure",
        severity=Severity.STRUCTURAL,
        passed=not findings,
        findings=findings,
        stats={
            "closed": closed,
            "total": len(threads),
            "deferred_to_a_later_part": deferred,
            "unregistered_left_open": unregistered_open,
        },
    )


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

#: Fixed evaluation order. Structural gates run first so a run that is going to
#: fail does so before any regeneration budget is spent on polish.
SOFT_GATES = (
    gate_name_collision,
    gate_banned_phrases,
    gate_repetition,
    gate_duration,
    gate_sentence_openers,
    gate_pacing_variance,
    gate_cliffhangers,
    gate_cast_discipline,
)


def run_gates(
    script: Script,
    cfg: GateConfig,
    *,
    tier_ladder: Sequence[str] = (),
    chapter_tiers: dict[str, str] | None = None,
    arc_of_chapter: dict[str, str] | None = None,
    expected_end_tier: str | None = None,
    expected_end_arc: str | None = None,
    opening_tier: str | None = None,
    threads: Sequence[dict] = (),
    arc_order: Sequence[str] = (),
    arcs_in_scope: Sequence[str] = (),
    story_scene_ids: Sequence[str] = (),
    story_continues: bool = False,
    planned_crossings: dict[str, tuple[str, str]] | None = None,
) -> GateReport:
    """Evaluate every gate in fixed order and return the combined report.

    Structural gates are skipped when their inputs are absent — a caller
    validating a hand-edited bundle has the script but may not have ledger
    snapshots. Skipping is recorded rather than silently passing.

    The name gate with no protected-names list is left out of the results
    and listed under `GateReport.not_run`: with nothing to match it passes
    anything, and a report listing it as passed claimed a check that did not
    happen. `story_continues` is whether the story goes on past this script
    (an earlier part), which decides the cliffhanger gate's exemption.
    """
    results: list[GateResult] = []
    not_run: list[str] = []

    if tier_ladder and chapter_tiers:
        results.append(
            gate_escalation(
                script,
                cfg,
                tier_ladder=tier_ladder,
                chapter_tiers=chapter_tiers,
                arc_of_chapter=arc_of_chapter,
                expected_end_tier=expected_end_tier,
                expected_end_arc=expected_end_arc,
                opening_tier=opening_tier,
                planned_crossings=planned_crossings,
            )
        )
    if threads:
        results.append(
            gate_thread_closure(
                script,
                cfg,
                threads=threads,
                arc_order=arc_order,
                arcs_in_scope=arcs_in_scope,
                story_scene_ids=story_scene_ids,
            )
        )

    for gate in SOFT_GATES:
        if gate is gate_name_collision and not cfg.protected_names:
            not_run.append(NAME_GATE_NOT_RUN)
        elif gate is gate_cliffhangers:
            results.append(gate(script, cfg, story_continues=story_continues))
        else:
            results.append(gate(script, cfg))
    return GateReport(results=results, not_run=tuple(not_run))


#: Why the name gate is missing from a report. One sentence, so every
#: rendering — `validate`'s `not_checked`, the bundle's `gates_not_run` —
#: says the same thing.
NAME_GATE_NOT_RUN = (
    "name_collision: no protected-names list was loaded, so no name in the script was checked"
)
