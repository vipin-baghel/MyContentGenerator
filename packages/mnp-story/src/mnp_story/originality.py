"""Originality enforcement. PRD section 6.2.1.

Four layers, cheapest first. Layers 1 and 3 are deterministic and free; layer 2
is prompt instruction (see `prompts/bible_system.md`); layer 4 is a single LLM
call on the bible.

The distinction that makes any of this tractable: copyright protects
*expression*, not ideas. Genre furniture — a weak hunter gaining a levelling
system, portals, guild ranks — is the genre, and a gate that flagged it would
fire on every viable story and promptly be switched off. What is blocked is
specific expression: named characters, named places and artefacts, and
distinctive plot sequences from an identifiable work.

These checks reduce a real risk. They do not eliminate it and are not legal
advice; the human read-through remains the last line.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from mnp_core.infra.errors import ConfigError, StoryStructureError
from mnp_core.models.script import Script

from mnp_story.gates import find_names, name_key, normalise_name

log = logging.getLogger(__name__)

CONFIG_DIR = Path(__file__).parent / "config"

#: Environment override, read like every other setting (PRD 3.1) and so
#: settable from `.env`.
NAMES_ENV = "MNP_PROTECTED_NAMES"

#: Where a populated list is looked for when no path is given, in order.
#: The packaged file ships empty on purpose — the repo must contain no
#: franchise names — which made "populate it" and "do not commit it" the
#: same instruction, and left the documented one-line command failing on a
#: correctly configured machine until `--protected-names` was added by hand.
#: A local sibling is gitignored, so both hold at once.
LOCAL_NAMES = (
    Path("config") / "protected_names.local.txt",
    CONFIG_DIR / "protected_names.local.txt",
)

#: Phrasings that ask for an adaptation rather than an invention. Matched
#: against the normalised premise (hyphens dropped: "re-telling" is
#: "retelling"). PRD 6.2.1's list, plus a few of the same shape.
#:
#: Each names the adaptation, not the word: `recap of` and `summary of` need
#: their "of", and a retelling is only one "of" something or of "the story
#: of" it. Bare, they refused trope premises the gate exists to let through
#: (AC20) — "a spy who must recap every mission to a ghost", "a scribe whose
#: summary decides who lives", "a summary execution", "a bard who can retell
#: any story into reality". A recap that names its title without "of" is the
#: name check's: the title is on the protected list.
INTENT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p)
    for p in (
        r"\brecaps?\s+of\b",
        r"\bsummar(?:y|ies)\s+of\b",
        r"\bfull\s+story\s+of\b",
        r"\bwhole\s+story\s+of\b",
        r"\bexplained\b",
        r"\bseason\s+\d+\s+of\b",
        r"\bchapters?\s+\d+.{0,12}\bof\b",
        r"\bepisodes?\s+\d+.{0,12}\bof\b",
        r"\bretell(?:s|ing|ings)?\s+of\b",
        r"\bretell(?:s|ing)?\s+(?:the\s+)?(?:whole\s+|full\s+)?(?:story|plot|events|tale)\s+of\b",
        r"\badapt(?:ation)?\s+of\b",
        r"\bbased\s+on\s+the\s+(?:manhwa|manga|manhua|anime|novel|game|series)\b",
    )
)


def _read_list(path: Path) -> list[str]:
    if not path.is_file():
        return []
    entries: list[str] = []
    # `utf-8-sig`: Notepad saves a byte-order mark, and read as `utf-8` it
    # stayed on the first line — so a `character:` prefix there never matched
    # and the first name was checked as "﻿character: <name>", i.e. never.
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        # Strip the informational `title:` / `character:` prefix.
        if ":" in line:
            head, tail = line.split(":", 1)
            if head.strip().lower() in {"title", "character", "place", "artefact", "artifact"}:
                line = tail.strip()
        if line:
            entries.append(line)
    return entries


def _default_name_paths() -> list[Path]:
    """Where to look when the operator named no file, most specific first."""
    paths: list[Path] = []
    if env := os.environ.get(NAMES_ENV, "").strip():
        paths.append(Path(env))
    paths.extend(LOCAL_NAMES)
    paths.append(CONFIG_DIR / "protected_names.txt")
    return paths


@dataclass
class ProtectedNames:
    """Normalised lookup for the name gate."""

    entries: tuple[str, ...] = ()
    allowlist: tuple[str, ...] = ()
    _normalised: frozenset[str] = field(default_factory=frozenset, init=False)
    _allowed: frozenset[str] = field(default_factory=frozenset, init=False)

    def __post_init__(self) -> None:
        self._normalised = frozenset(n for n in (name_key(e) for e in self.entries) if n)
        self._allowed = frozenset(n for n in (name_key(e) for e in self.allowlist) if n)

    @classmethod
    def load(
        cls,
        path: Path | None = None,
        allowlist_path: Path | None = None,
        *,
        required: bool = True,
    ) -> ProtectedNames:
        """Load the list, discovering a local one when no path is given.

        An explicit `path` is used exactly as given and never second-guessed;
        discovery only fills in the default. A path that was asked for and
        does not exist is an error whether or not a list is `required`,
        because falling back silently is how an operator ends up believing a
        gate ran: `validate --protected-names typo.txt` used to check against
        nothing and stamp `pass`. `required` only decides whether finding
        nothing by discovery is an error.
        """
        explicit = path is not None
        searched = [Path(path)] if explicit else _default_name_paths()
        allowlist_path = allowlist_path or CONFIG_DIR / "protected_names.allowlist.txt"

        chosen = next((p for p in searched if p.is_file() and _read_list(p)), None)
        if chosen is None:
            chosen = next((p for p in searched if p.is_file()), searched[-1])

        if (required or explicit) and not chosen.is_file():
            raise ConfigError(f"protected names list not found at {chosen}")

        names = _read_list(chosen)
        if required and not names:
            # An empty list is a gate that silently does nothing, which is
            # worse than no gate because it reads as protection.
            where = (
                str(chosen)
                if explicit
                else "\n".join(f"  {p}" for p in searched) + f"\n  (or set {NAMES_ENV})"
            )
            raise ConfigError(
                f"no protected names found. Looked in:\n{where}\n\n"
                "The originality name gate would pass everything. Populate one "
                "of these with the titles and character names you risk "
                "colliding with, or pass --no-name-gate to disable the check "
                "deliberately."
            )
        if not explicit and chosen.name.endswith(".local.txt"):
            log.debug("using local protected-names list %s", chosen)
        return cls(entries=tuple(names), allowlist=tuple(_read_list(allowlist_path)))

    @property
    def max_tokens(self) -> int:
        return max((len(n.split()) for n in self._normalised), default=1)

    def find_in(self, text: str, *, proper_nouns: bool = False) -> list[str]:
        """Protected names appearing in `text` as whole token sequences.

        Whole-sequence matching is the point: substring matching would fire on
        a generic word that happens to sit inside a protected title. Through
        `gates.find_names`, the matcher the script gate uses too;
        `proper_nouns` is its rule for running text.
        """
        return find_names(text, self._normalised, self._allowed, proper_nouns=proper_nouns)

    def as_tuple(self) -> tuple[str, ...]:
        """Entries in the form the quality gates expect: the allowlist applied.

        An allowlisted entry is a confirmed false positive (PRD 6.2.1), and it
        used to reach the script gate anyway — so a name the blueprint check
        had cleared failed every chapter that said it.
        """
        return tuple(e for e in self.entries if name_key(e) not in self._allowed)


# ---------------------------------------------------------------------------
# Layer 1 — premise guard
# ---------------------------------------------------------------------------


#: `script.json` carries the premise as provenance and refuses a longer one
#: (`Script.premise`). The contract first sees it at bundle write, after every
#: paid call, and a shortened premise changes the run's fingerprint so
#: `--resume` refuses it. Reproduced: a 576-character `--premise-file` passed
#: `--dry-run`, and a real run on it would have been lost whole.
MAX_PREMISE_CHARS = next(
    m.max_length for m in Script.model_fields["premise"].metadata if hasattr(m, "max_length")
)


def check_premise(premise: str, protected: ProtectedNames) -> None:
    """Reject a premise asking for an adaptation. Runs before any API call.

    Raises ConfigError rather than a story error: the operator asked for
    something the tool does not do, which is a usage mistake, not a generation
    failure.
    """
    if not premise or not premise.strip():
        raise ConfigError("premise is empty")
    if len(premise.strip()) > MAX_PREMISE_CHARS:
        raise ConfigError(
            f"premise is {len(premise.strip())} characters; script.json holds at "
            f"most {MAX_PREMISE_CHARS}. A premise is one or two sentences: put "
            "the story you want in it and leave the telling to the blueprint."
        )

    normalised = normalise_name(premise)

    for pattern in INTENT_PATTERNS:
        match = pattern.search(normalised)
        if match:
            raise ConfigError(
                f"premise looks like a request to adapt an existing work "
                f"(matched {match.group(0).strip()!r}). This pipeline invents "
                "stories and has no mode that retells one. Describe the story "
                "you want invented instead, e.g. 'a disgraced healer who can "
                "only cure others by taking their wounds'."
            )

    hits = protected.find_in(premise)
    if hits:
        raise ConfigError(
            f"premise names a protected work or character: {hits}. This "
            "pipeline invents stories and does not adapt them. Describe the "
            "premise in your own terms without naming an existing work."
        )


# ---------------------------------------------------------------------------
# Layer 3 — name collision gate on the bible
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NameCollision:
    collisions: list[str]

    @property
    def clean(self) -> bool:
        return not self.collisions


def check_bible_names(
    proper_nouns: list[str],
    protected: ProtectedNames,
    running_text: Sequence[str] = (),
) -> NameCollision:
    """Every invented name in the bible, against the protected list.

    `proper_nouns` are the bible's name fields, matched in any case.
    `running_text` is its prose (`StoryBible.running_text`): a place or an
    artefact has no field of its own and is named only there — the setting,
    the rules, the hook — so it is searched as the script gate searches
    narration (`proper_nouns=True`), and a hit is a collision like any other.
    Unread, a protected place in `world.setting` passed the gate.
    """
    hits: list[str] = []
    searched = [(noun, False) for noun in proper_nouns]
    searched += [(text, True) for text in running_text]
    for text, prose in searched:
        for hit in protected.find_in(text, proper_nouns=prose):
            if hit not in hits:
                hits.append(hit)
    return NameCollision(collisions=hits)


def raise_for_collisions(collision: NameCollision, *, attempts: int) -> None:
    if not collision.clean:
        raise StoryStructureError(
            f"bible still uses protected names {collision.collisions} after "
            f"{attempts} attempts. Regenerate with a different premise, or "
            "review whether these entries belong in the protected list."
        )
