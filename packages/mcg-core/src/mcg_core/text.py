"""Quote text rules: normalisation, locking, similarity, clause splitting.

PRD 5.2 and 6.4. The verbatim guarantee rests on this module: a locked
quote's identity is its NFC form with whitespace collapsed, and straight and
curly quotes/apostrophes count as the same character (a typed `'` and a
pasted `’` are the same quote). Nothing here ever changes a word, its
spelling, or the order of words.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata

#: Characters treated as equal when comparing quotes, mapped to one form.
_EQUIVALENT = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "‚": "'",
        "′": "'",
        "“": '"',
        "”": '"',
        "„": '"',
        "″": '"',
        " ": " ",
    }
)

_SPACE = re.compile(r"\s+")
_WORD = re.compile(r"[\w']+", re.UNICODE)


def clean(text: str) -> str:
    """The text as it will be stored and drawn: NFC, whitespace collapsed.

    Keeps the operator's own quote marks and punctuation; only runs of
    whitespace (newlines, tabs, double spaces) become one space.
    """
    return _SPACE.sub(" ", unicodedata.normalize("NFC", text)).strip()


def comparable(text: str) -> str:
    """The form two quotes are compared in: `clean`, quote marks unified."""
    return clean(text).translate(_EQUIVALENT)


def same_text(a: str, b: str) -> bool:
    """Whether `b` is the locked quote `a`, word for word."""
    return comparable(a) == comparable(b)


def lock_hash(text: str) -> str:
    """SHA-256 of a quote's comparable form, recorded when it is locked."""
    return "sha256:" + hashlib.sha256(comparable(text).encode("utf-8")).hexdigest()


def tokens(text: str) -> list[str]:
    """Lower-cased words, apostrophes kept (`don't`), punctuation dropped."""
    return [t.strip("'") for t in _WORD.findall(comparable(text).lower()) if t.strip("'")]


def word_count(text: str) -> int:
    return len(tokens(text))


def similarity(a: str, b: str) -> float:
    """Token-sequence similarity in [0, 1]: order-aware, case and punctuation blind."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    return difflib.SequenceMatcher(None, ta, tb, autojunk=False).ratio()


#: Where a quote may be split, strongest first: sentence ends, then clause
#: punctuation. A split always falls after the mark, at a space.
_BREAKS = (
    re.compile(r"(?<=[.!?…])\s+"),
    re.compile(r"(?<=[;:—–])\s+|\s+(?=[—–])"),
    re.compile(r"(?<=,)\s+"),
)


def _words(text: str) -> int:
    return len(text.split())


def split_clauses(text: str, max_words: int) -> list[str]:
    """Split `text` into parts of at most `max_words` words where possible.

    Splits at the strongest boundary that helps — sentence ends, then
    `; : —`, then commas — and only at plain spaces as a last resort, into
    balanced halves. Joining the parts with single spaces gives back
    `clean(text)` exactly: no word is changed, dropped, or reordered.
    """
    whole = clean(text)
    if not whole:
        return []
    return _split(whole, max_words, 0)


def _split(text: str, max_words: int, level: int) -> list[str]:
    if _words(text) <= max_words:
        return [text]
    if level < len(_BREAKS):
        pieces = [p for p in _BREAKS[level].split(text) if p]
        if len(pieces) > 1:
            merged = _merge(pieces, max_words)
            out: list[str] = []
            for piece in merged:
                out += _split(piece, max_words, level + 1)
            return out
        return _split(text, max_words, level + 1)
    # No punctuation left to use: balanced word chunks.
    words = text.split(" ")
    chunks = -(-len(words) // max_words)
    size = -(-len(words) // chunks)
    return [" ".join(words[i : i + size]) for i in range(0, len(words), size)]


def _merge(pieces: list[str], max_words: int) -> list[str]:
    """Join neighbouring pieces greedily while they fit, so a split at a
    comma does not leave a two-word fragment on its own."""
    merged: list[str] = []
    for piece in pieces:
        if merged and _words(merged[-1]) + _words(piece) <= max_words:
            merged[-1] = f"{merged[-1]} {piece}"
        else:
            merged.append(piece)
    return merged


#: A generated line that names who said it: `— Name`, `- Name` at the end,
#: or `said <Proper Name>` / `<Proper Name> said`.
_ATTRIBUTION = re.compile(
    r"(?:\s[—–-]{1,2}\s*[A-Z][\w.'-]+(?:\s+[A-Z][\w.'-]+)*\s*$)"
    r"|(?:\bsaid\s+[A-Z][a-z]+)|(?:\b[A-Z][a-z]+\s+(?:once\s+)?said\b)"
)


def strip_attribution(text: str) -> tuple[str, bool]:
    """`text` without a trailing `— Name` attribution, and whether one was found.

    Generated quotes never carry an attribution (PRD 6.3). Only a trailing
    dash-name is removed; a `said Name` inside the sentence is reported but
    left, since removing it would change the sentence.
    """
    stripped = clean(text)
    match = _ATTRIBUTION.search(stripped)
    if not match:
        return stripped, False
    if match.group(0).lstrip().startswith(("—", "–", "-")):
        return stripped[: match.start()].rstrip(), True
    return stripped, True


def slug(text: str, words: int = 4, max_len: int = 40) -> str:
    """`discipline-is-choosing-what` from a quote: its first words, ASCII."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    parts = re.findall(r"[a-z0-9]+", ascii_text.lower())[:words]
    return ("-".join(parts) or "quote")[:max_len].strip("-")
