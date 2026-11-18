"""Where quotes come from. PRD 6.2 (Mode A), 6.3 (Mode B), 6.4 (locking).

Mode A, `provide`: the operator's exact text, locked at once, no LLM call.
Mode B, `suggest` / `more`: candidates from the LLM, kept round after round;
`select` locks the operator's picks (optionally edited) the same way.

After locking, a quote's wording is fixed for the life of the batch.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from pathlib import Path

from mcg_content import prompts
from mcg_content.llm import USAGE_FILE, LLMSession, Rejected
from mcg_core import text
from mcg_core.batchdir import BatchDir
from mcg_core.config import Config
from mcg_core.history import History
from mcg_core.infra.errors import ConfigError
from mcg_core.models.batch import (
    Batch,
    Candidate,
    Format,
    LockedQuote,
    ProvidedQuote,
    Request,
    Round,
    Selection,
    Source,
)

log = logging.getLogger(__name__)

#: A quote longer than this is warned about: long for one image.
LONG_QUOTE_CHARS = 280
#: `<quote> — Name`: a trailing em/en dash followed by something shaped like
#: a name (capitalised words, a few particles), so an em dash inside the
#: sentence ("Discipline — not motivation — wins") is never read as one.
_DASH_ATTRIBUTION = re.compile(
    r"^(?P<text>.*\S)\s+[—–]{1,2}\s*"
    r"(?P<who>[A-Z][\w.'-]*(?:\s+(?:[A-Z][\w.'-]*|of|the|de|da|van|von|bin|al|ibn)){0,5})\s*$"
)


def default_batch_id(theme: str) -> str:
    year, week, _ = date.today().isocalendar()
    return f"{year}-w{week:02d}-{text.slug(theme or 'quotes', words=3)}"


def history_for(config: Config) -> History:
    return History(Path(config.content.history.file))


def _new_batch_dir(output: Path) -> BatchDir:
    batch = BatchDir(output)
    if batch.exists():
        raise ConfigError(
            f"{output} is already a batch; choose another -o, or use `more` / `select` on it"
        )
    output.mkdir(parents=True, exist_ok=True)
    return batch


# -- Mode A -------------------------------------------------------------------


def split_attribution(line: str, attribution: str | None = None) -> ProvidedQuote:
    """A quote as typed: a trailing `— Name` (em or en dash) is its
    attribution, unless one is given explicitly."""
    stripped = line.strip().lstrip("﻿")
    if attribution:
        return ProvidedQuote(text=stripped, attribution=attribution)
    match = _DASH_ATTRIBUTION.match(stripped)
    if match:
        return ProvidedQuote(text=match["text"], attribution=match["who"].strip())
    return ProvidedQuote(text=stripped)


def parse_quote_lines(raw: str) -> list[ProvidedQuote]:
    """One quote per line; blank lines and `#` comments ignored."""
    quotes = []
    for line in raw.splitlines():
        stripped = line.strip().lstrip("﻿")
        if stripped and not stripped.startswith("#"):
            quotes.append(split_attribution(stripped))
    return quotes


def provide(
    output: Path,
    quotes: list[ProvidedQuote],
    *,
    config: Config,
    formats: list[Format],
    framing: str,
) -> tuple[BatchDir, list[str]]:
    """Mode A: lock the operator's quotes as given. Returns warnings."""
    cleaned: list[ProvidedQuote] = []
    seen: dict[str, int] = {}
    for i, q in enumerate(quotes, 1):
        body = text.clean(q.text)
        if not body:
            raise ConfigError(f"quote {i} is empty")
        key = text.comparable(body).lower()
        if key in seen:
            raise ConfigError(f"quote {i} repeats quote {seen[key]} in this batch")
        seen[key] = i
        who = text.clean(q.attribution) if q.attribution else None
        cleaned.append(ProvidedQuote(text=body, attribution=who or None))
    if not cleaned:
        raise ConfigError("no quotes given")

    batch = _new_batch_dir(output)
    batch.write_batch(
        Batch(
            batch_id=batch.batch_id,
            mode="provided",
            formats=formats,
            framing=framing,
            reel_target_s=config.content.reel.target_s,
        )
    )
    batch.write_request(Request(mode="provided", quotes=cleaned))
    history = history_for(config)
    warnings: list[str] = []
    locked = []
    for i, q in enumerate(cleaned, 1):
        if len(q.text) > LONG_QUOTE_CHARS:
            warnings.append(
                f"quote {i} is {len(q.text)} characters: long for one image; it will become a "
                "carousel"
            )
        match = history.closest(q.text, config.content.history.near_duplicate_threshold)
        if match:
            warnings.append(
                f"quote {i} is close to one used on {match.used_on} "
                f"({match.similarity:.0%}): {match.text!r}"
            )
        locked.append(_lock(i, q.text, q.attribution, "provided", formats, None, match))
    batch.write_selection(Selection(quotes=locked))
    return batch, warnings


def _lock(
    index: int,
    body: str,
    attribution: str | None,
    source: Source,
    formats: list[Format],
    candidate: int | None,
    match: object,
) -> LockedQuote:
    return LockedQuote(
        piece_id=f"p{index:02d}-{text.slug(body)}",
        text=body,
        attribution=attribution,
        source=source,
        lock_sha256=text.lock_hash(body),
        candidate=candidate,
        formats=formats,
        history_match=match,  # type: ignore[arg-type]
    )


# -- Mode B -------------------------------------------------------------------


def _suggest_prompt(
    request: Request,
    existing: list[Candidate],
    history: list[str],
    *,
    count: int,
    like: list[Candidate],
    note: str,
) -> str:
    brief = {
        "theme": request.theme,
        "tone": request.tone or "any",
        "audience": request.audience or "people building discipline and resilience",
        "avoid": request.avoid,
        "count": count,
    }
    parts = [
        f"Write exactly {count} candidate lines.",
        "Brief:\n" + json.dumps(brief, ensure_ascii=False, indent=2),
    ]
    if like:
        parts.append(
            "Write new lines in the spirit of these (same energy and shape, different "
            "ideas; do not reword them):\n" + "\n".join(f"- {c.text}" for c in like)
        )
    if note:
        parts.append(f"Direction from the account owner for this round: {note}")
    if existing:
        parts.append(
            "Already suggested in this batch (do not repeat or reword):\n"
            + "\n".join(f"- {c.text}" for c in existing)
        )
    if history:
        parts.append(
            "Already posted by this account (do not repeat or reword):\n"
            + "\n".join(f"- {t}" for t in history)
        )
    return "\n\n".join(parts)


def _parse_candidates(data: dict) -> list[dict]:
    items = data.get("candidates")
    if not isinstance(items, list) or not items:
        raise Rejected("`candidates` must be a non-empty list")
    usable = [c for c in items if isinstance(c, dict) and text.clean(str(c.get("text", "")))]
    if not usable:
        raise Rejected("every candidate's `text` was empty")
    return usable


def _round(
    batch: BatchDir,
    session: LLMSession,
    config: Config,
    *,
    count: int,
    like_numbers: list[int],
    note: str,
) -> tuple[list[Candidate], list[str]]:
    request = batch.request()
    current = batch.candidates()
    by_n = current.by_number()
    missing = [n for n in like_numbers if n not in by_n]
    if missing:
        raise ConfigError(f"--like names no candidate {missing}; this batch has 1–{len(by_n)}")
    like = [by_n[n] for n in like_numbers]
    history = history_for(config)
    raw = session.call(
        stage="suggest",
        system=prompts.SUGGEST_SYSTEM,
        user=_suggest_prompt(
            request,
            current.candidates,
            history.recent_texts(),
            count=count,
            like=like,
            note=note,
        ),
        schema=prompts.SUGGEST_SCHEMA,
        parse=_parse_candidates,
    )
    warnings: list[str] = []
    if len(raw) != count:
        warnings.append(f"asked for {count} candidates, got {len(raw)}")
    number = max(by_n, default=0)
    round_no = len(current.rounds) + 1
    seen = {text.comparable(c.text).lower() for c in current.candidates}
    added: list[Candidate] = []
    threshold = config.content.history.near_duplicate_threshold
    for item in raw[: max(count, 1)]:
        body, stripped = text.strip_attribution(str(item["text"]))
        key = text.comparable(body).lower()
        if not body or key in seen:
            continue
        seen.add(key)
        number += 1
        candidate = Candidate(
            n=number,
            round=round_no,
            text=body,
            angle=str(item.get("angle") or ""),
            tone=[str(t).lower() for t in item.get("tone") or []][:3],
            fits=[f for f in item.get("fits") or [] if f in ("post", "reel")],
            cliche_risk=item.get("cliche_risk")
            if item.get("cliche_risk") in ("low", "medium", "high")
            else "medium",
            resembles_known=item.get("resembles_known") or None,
            attribution_stripped=stripped,
            history_match=history.closest(body, threshold),
        )
        added.append(candidate)
        if stripped:
            warnings.append(f"candidate {number}: an attribution was removed")
    current.rounds.append(
        Round(
            round=round_no,
            backend=session.backend,
            model=session.model,
            count=count,
            like=like_numbers,
            note=note,
        )
    )
    current.candidates.extend(added)
    batch.write_candidates(current)
    return added, warnings


def suggest(
    output: Path,
    *,
    config: Config,
    theme: str,
    tone: str,
    audience: str,
    avoid: list[str],
    count: int,
    formats: list[Format],
    framing: str,
    session: LLMSession | None = None,
) -> tuple[BatchDir, list[Candidate], list[str]]:
    if not theme.strip():
        raise ConfigError("--theme is required for suggestions")
    batch = _new_batch_dir(output)
    batch.write_batch(
        Batch(
            batch_id=batch.batch_id,
            mode="suggested",
            formats=formats,
            framing=framing,
            reel_target_s=config.content.reel.target_s,
            theme=theme,
            tone=tone,
            audience=audience,
        )
    )
    batch.write_request(
        Request(
            mode="suggested",
            theme=theme,
            tone=tone,
            audience=audience,
            avoid=avoid,
            count=count,
        )
    )
    session = session or LLMSession.from_config(config, batch.path / USAGE_FILE)
    added, warnings = _round(batch, session, config, count=count, like_numbers=[], note="")
    return batch, added, warnings


def more(
    batch: BatchDir,
    *,
    config: Config,
    count: int,
    like: list[int],
    note: str,
    session: LLMSession | None = None,
) -> tuple[list[Candidate], list[str]]:
    batch.require()
    if batch.batch().mode != "suggested":
        raise ConfigError(
            f"{batch.path} holds provided quotes; `more` is for suggested batches"
        )
    if batch.has_selection():
        raise ConfigError(f"{batch.path} already has a locked selection; start a new batch")
    session = session or LLMSession.from_config(config, batch.path / USAGE_FILE)
    return _round(batch, session, config, count=count, like_numbers=like, note=note)


def select(
    batch: BatchDir,
    *,
    config: Config,
    picks: list[int],
    edits: dict[int, str],
    formats: list[Format] | None,
) -> tuple[Selection, list[str]]:
    """Lock the picked candidates, edited where asked, in the order picked."""
    batch.require()
    meta = batch.batch()
    if meta.mode != "suggested":
        raise ConfigError(f"{batch.path} holds provided quotes, already locked")
    if batch.has_selection():
        raise ConfigError(f"{batch.path} already has a locked selection")
    if not picks:
        raise ConfigError("pick at least one candidate (--pick 2,5,7)")
    if len(set(picks)) != len(picks):
        raise ConfigError("a candidate is picked twice")
    stray = sorted(set(edits) - set(picks))
    if stray:
        raise ConfigError(f"--edit names candidates that are not picked: {stray}")
    by_n: dict[int, Candidate] = batch.candidates().by_number()
    missing = [n for n in picks if n not in by_n]
    if missing:
        raise ConfigError(f"no candidate {missing}; this batch has 1–{max(by_n, default=0)}")

    chosen_formats = formats or meta.formats
    if formats and formats != meta.formats:
        meta.formats = formats
        batch.write_batch(meta)
    history = history_for(config)
    threshold = config.content.history.near_duplicate_threshold
    warnings: list[str] = []
    locked = []
    for i, n in enumerate(picks, 1):
        candidate = by_n[n]
        source: Source = "suggested"
        body = candidate.text
        if n in edits:
            edited = text.clean(edits[n])
            if not edited:
                raise ConfigError(f"the edit of candidate {n} is empty")
            if edited != body:
                body, source = edited, "suggested_edited"
        match = history.closest(body, threshold)
        if match:
            warnings.append(
                f"candidate {n} is close to one used on {match.used_on} "
                f"({match.similarity:.0%}): {match.text!r}"
            )
        locked.append(_lock(i, body, None, source, chosen_formats, n, match))
    selection = Selection(quotes=locked)
    batch.write_selection(selection)
    return selection, warnings
