"""Planning: one LLM call per locked quote, assembled into `piece.json`. PRD 6.5.

The model writes everything around the quote — hooks, body lines, CTA,
captions, hashtags, alt text, image subjects — and never the quote itself.
`assemble` places the locked text into every slot that shows or speaks it,
split at clause boundaries by deterministic code (`text.split_clauses`), so
the model has no way to misquote it.

A reply that breaks a checkable rule (too many words on screen, a reel
estimated over the cap, a caption too long) is sent back with the reason
(`Rejected`). After assembly the full gates run; a text-fit failure is
answered deterministically by splitting the quote finer (more slides, more
beats), never by asking the model to change it.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from mcg_content import prompts
from mcg_content.llm import USAGE_FILE, LLMSession, Rejected
from mcg_core import gates, text
from mcg_core.batchdir import BatchDir
from mcg_core.config import Config
from mcg_core.history import History
from mcg_core.infra.errors import ConfigError, McgError
from mcg_core.infra.hashing import derive_seed
from mcg_core.models.batch import Batch, LockedQuote
from mcg_core.models.piece import (
    Beat,
    Cover,
    Layout,
    Piece,
    PostPlan,
    Provenance,
    Quote,
    ReelPlan,
    Slide,
    piece_path,
    write_piece,
)
from mcg_core.styles import StylePreset, spread

log = logging.getLogger(__name__)

#: Finer and finer splits tried when the quote does not fit (PRD 6.7 text_fit).
POST_SPLITS = (gates.QUOTE_SLIDE_MAX_WORDS, 18, 12)
REEL_SPLITS = (gates.QUOTE_BEAT_MAX_WORDS, 10, 7)
MAX_BODY_BEATS = 3
MAX_COVER_WORDS = 5
FALLBACK_SUBJECT = "a quiet horizon at first light, wide open sky"


@dataclass
class PlanOutcome:
    piece_id: str
    status: str  # pass | warn | fail | error | skipped
    notes: list[str] = field(default_factory=list)
    path: Path | None = None


# -- presets ------------------------------------------------------------------


def choose_presets(
    quotes: list[LockedQuote],
    tones: list[list[str]],
    styles: dict[str, StylePreset],
    recent: list[str],
    forced: str | None = None,
) -> list[str]:
    """One preset per quote: the best mood match, spread so none repeats
    until each has been used (PRD 6.6). `forced` puts every piece on one."""
    if forced:
        if forced not in styles:
            raise ConfigError(f"unknown style preset {forced!r}; known: {sorted(styles)}")
        return [forced] * len(quotes)
    eligible = sorted(styles)

    def score(preset: StylePreset, wanted: list[str]) -> float:
        moods = set(preset.moods)
        hits = sum(1 for t in wanted if t in moods)
        return hits + (0.25 if "any" in moods else 0.0)

    preferred: list[str | None] = []
    for wanted in tones:
        ranked = sorted(eligible, key=lambda s: (-score(styles[s], wanted), s))
        best = ranked[0]
        preferred.append(best if score(styles[best], wanted) >= 1 else None)
    return spread(len(quotes), eligible, recent=recent, preferred=preferred)


# -- prompt -------------------------------------------------------------------


def _user_prompt(
    lq: LockedQuote, meta: Batch, preset: StylePreset, config: Config, formats: list[str]
) -> str:
    wpm = config.content.reel.words_per_minute
    quote_s = text.word_count(lq.text) / wpm * 60
    facts: dict[str, object] = {
        "quote": lq.text,
        "formats": formats,
        "style_preset": {
            "id": preset.id,
            "label": preset.label,
            "kind": preset.kind,
            "subjects": preset.subjects_hint or "abstract, no subject needed",
        },
        "account_handle": config.brand.handle,
        "batch_theme": meta.theme or None,
        "batch_tone": meta.tone or None,
    }
    if "reel" in formats:
        cap = config.reel.max_s - gates.CAP_HEADROOM_S
        facts["reel"] = {
            "framing": meta.framing,
            "target_seconds": meta.reel_target_s,
            "never_over_seconds": cap,
            "speaking_rate_wpm": wpm,
            "the_quote_alone_takes_seconds": round(quote_s, 1),
            "spoken_words_for_hook_body_and_cta_together": _word_budget(lq.text, meta, config),
            "body_beats": "1 to 3" if meta.framing == "full" else "none",
            "max_words_on_screen": config.content.reel.max_words_on_screen,
            "cover_text_max_words": MAX_COVER_WORDS,
        }
    return "Plan this piece. Reply with JSON following the schema.\n\n" + json.dumps(
        facts, ensure_ascii=False, indent=2
    )


def _word_budget(quote: str, meta: Batch, config: Config) -> int:
    """About how many spoken words the hook, body and CTA may use together
    for the reel to land on its target, from the same arithmetic as
    `gates.estimate_reel_s`. Models count words far better than seconds."""
    wpm = config.content.reel.words_per_minute
    lines = {"none": 0, "light": 2, "full": 4}[meta.framing]
    if not lines:
        return 0
    quote_beats = len(text.split_clauses(quote, gates.QUOTE_BEAT_MAX_WORDS))
    pad = (config.tts.lead_in_ms + config.tts.tail_out_ms) / 1000.0
    fixed = (
        text.word_count(quote) / wpm * 60 + pad * (quote_beats + lines) + config.reel.end_hold_s
    )
    return max(int((meta.reel_target_s - fixed) * wpm / 60), 8)


def _system(config: Config) -> str:
    return prompts.PLAN_SYSTEM.format(
        max_words=config.content.reel.max_words_on_screen,
        hashtags=config.content.caption.max_hashtags,
    )


# -- assembly -----------------------------------------------------------------


def _hashtags(raw: list, limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in raw or []:
        tag = "#" + "".join(str(item).split()).lstrip("#")
        key = tag.lower()
        if len(tag) > 1 and key not in seen:
            seen.add(key)
            out.append(tag)
    return out[:limit]


def _caption(hook: str, body: str, config: Config) -> str:
    cta = config.content.caption.cta.replace("{handle}", config.brand.handle).strip()
    parts = [text.clean(hook), body.strip(), cta]
    return "\n\n".join(p for p in parts if p)


def _emphasis(words: list, quote: str) -> list[str]:
    allowed = set(text.tokens(quote))
    out = []
    for w in words or []:
        token = text.tokens(str(w))
        if len(token) == 1 and token[0] in allowed and token[0] not in out:
            out.append(token[0])
    return out[:3]


def _need(value: object, what: str) -> str:
    body = text.clean(str(value or ""))
    if not body:
        raise Rejected(f"{what} is empty")
    return body


def assemble(
    lq: LockedQuote,
    data: dict,
    *,
    meta: Batch,
    preset: StylePreset,
    config: Config,
    backend: str,
    model: str,
    carousel: bool = False,
    post_split: int = POST_SPLITS[0],
    reel_split: int = REEL_SPLITS[0],
) -> Piece:
    """Build the piece from a plan reply, inserting the locked quote."""
    formats = list(lq.formats)
    seed = lambda slot: derive_seed(lq.piece_id, slot)  # noqa: E731
    max_words = config.content.reel.max_words_on_screen
    limit = config.content.caption.max_hashtags
    post = reel = None

    if "post" in formats:
        p = data.get("post") or {}
        subject = _need(p.get("image_subject"), "post.image_subject")
        emphasis = _emphasis(p.get("emphasis"), lq.text)
        parts = text.split_clauses(lq.text, post_split)
        is_carousel = carousel or len(parts) > 1
        slides: list[Slide] = []
        if is_carousel:
            slides.append(
                Slide(
                    role="hook",
                    text=_need(p.get("hook_slide"), "post.hook_slide"),
                    image_subject=subject,
                    seed=seed("post.1"),
                )
            )
        for i, part in enumerate(parts):
            first = i == 0 and not is_carousel
            slides.append(
                Slide(
                    role="quote",
                    text=part,
                    image_subject=subject if first else None,
                    seed=seed("post.1") if first else None,
                    layout=Layout(align=preset.type.align, emphasis=emphasis),
                    attribution=lq.attribution if i == len(parts) - 1 else None,
                )
            )
        if is_carousel:
            slides.append(Slide(role="cta", text=_need(p.get("cta_slide"), "post.cta_slide")))
        caption = _caption(
            _need(p.get("caption_hook"), "post.caption_hook"),
            str(p.get("caption_body") or ""),
            config,
        )
        hashtags = _hashtags(p.get("hashtags"), limit)
        full = gates.compose_caption(caption, hashtags)
        if len(full) > config.content.caption.max_chars:
            raise Rejected(
                f"post caption is {len(full)} characters with hashtags; keep it under "
                f"{config.content.caption.max_chars - 200}"
            )
        post = PostPlan(
            kind="carousel" if is_carousel else "single",
            size=config.post.size,
            slides=slides,
            caption=caption,
            hashtags=hashtags,
            alt_text=text.clean(str(p.get("alt_text") or "")),
        )

    if "reel" in formats:
        r = data.get("reel") or {}
        beats: list[Beat] = []
        problems: list[str] = []

        def line(item: dict | None, role: str, *, image: bool) -> None:
            item = item or {}
            n = len(beats) + 1
            vo = _need(item.get("vo"), f"reel {role}.vo")
            on_screen = _need(item.get("on_screen"), f"reel {role}.on_screen")
            if text.word_count(on_screen) > max_words:
                problems.append(
                    f"{role} on_screen has {text.word_count(on_screen)} words (max {max_words})"
                )
            subject = (
                _need(item.get("image_subject"), f"reel {role}.image_subject")
                if image
                else None
            )
            beats.append(
                Beat(
                    id=f"b{n}",
                    role=role,  # type: ignore[arg-type]
                    vo=vo,
                    on_screen=on_screen,
                    image_subject=subject,
                    seed=seed(f"reel.b{n}") if image else None,
                )
            )

        if meta.framing in ("light", "full"):
            line(r.get("hook"), "hook", image=True)
        if meta.framing == "full":
            body = r.get("body") or []
            if not body:
                problems.append("full framing needs 1 to 3 body beats")
            if len(body) > MAX_BODY_BEATS:
                problems.append(f"{len(body)} body beats (max {MAX_BODY_BEATS})")
            for item in body[:MAX_BODY_BEATS]:
                line(item, "body", image=True)
        subjects = [
            text.clean(str(s)) for s in r.get("quote_image_subjects") or [] if str(s).strip()
        ]
        if not subjects:
            subjects = [beats[-1].image_subject] if beats else [FALLBACK_SUBJECT]
        q_emphasis = _emphasis(r.get("quote_emphasis"), lq.text)
        first_quote = ""
        for i, part in enumerate(text.split_clauses(lq.text, reel_split)):
            n = len(beats) + 1
            first_quote = first_quote or f"b{n}"
            beats.append(
                Beat(
                    id=f"b{n}",
                    role="quote",
                    vo=part,
                    on_screen=part,
                    image_subject=subjects[i % len(subjects)],
                    seed=seed(f"reel.b{n}"),
                    emphasis=q_emphasis,
                )
            )
        if meta.framing in ("light", "full"):
            line(r.get("cta"), "cta", image=False)
        cover_text = _need(r.get("cover_text"), "reel.cover_text")
        if text.word_count(cover_text) > MAX_COVER_WORDS:
            problems.append(
                f"cover_text has {text.word_count(cover_text)} words (max {MAX_COVER_WORDS})"
            )
        caption = _caption(
            _need(r.get("caption_hook"), "reel.caption_hook"),
            str(r.get("caption_body") or ""),
            config,
        )
        hashtags = _hashtags(r.get("hashtags"), limit)
        if len(gates.compose_caption(caption, hashtags)) > config.content.caption.max_chars:
            problems.append("reel caption is too long")
        reel = ReelPlan(
            target_s=meta.reel_target_s,
            framing=meta.framing,
            voice=config.tts.voice,
            beats=beats,
            cover=Cover(text=cover_text, from_beat=first_quote),
            caption=caption,
            hashtags=hashtags,
        )
        reel.estimated_s = gates.estimate_reel_s(reel, config)
        cap = config.reel.max_s - gates.CAP_HEADROOM_S
        if reel.estimated_s > cap:
            quote_only = gates.estimate_reel_s(
                reel.model_copy(update={"beats": [b for b in beats if b.role == "quote"]}),
                config,
            )
            if quote_only > cap:
                raise ConfigError(
                    f"{lq.piece_id}: the quote alone runs about {quote_only:.0f} s spoken, "
                    f"over the {cap:.0f} s reel limit; make it a post only (--formats post)"
                )
            problems.append(
                f"the reel is estimated at {reel.estimated_s:.0f} s, over {cap:.0f} s; the "
                f"quote alone takes {quote_only:.0f} s, so shorten the hook, body and CTA "
                "lines "
                "(fewer body beats, fewer words)"
            )
        if problems:
            raise Rejected("; ".join(problems))

    return Piece(
        piece_id=lq.piece_id,
        batch_id=meta.batch_id,
        quote=Quote(
            text=lq.text,
            attribution=lq.attribution,
            source=lq.source,
            lock_sha256=lq.lock_sha256,
        ),
        formats=formats,  # type: ignore[arg-type]
        style_preset=preset.id,
        post=post,
        reel=reel,
        provenance=Provenance(backend=backend, model=model),
    )


def fit_and_gate(
    lq: LockedQuote,
    data: dict,
    *,
    meta: Batch,
    preset: StylePreset,
    config: Config,
    styles: dict[str, StylePreset],
    backend: str,
    model: str,
    carousel: bool,
) -> tuple[Piece, gates.GateReport]:
    """Assemble, then split the quote finer until every text block fits."""
    last: tuple[Piece, gates.GateReport] | None = None
    for post_split, reel_split in zip(POST_SPLITS, REEL_SPLITS, strict=True):
        piece = assemble(
            lq,
            data,
            meta=meta,
            preset=preset,
            config=config,
            backend=backend,
            model=model,
            carousel=carousel,
            post_split=post_split,
            reel_split=reel_split,
        )
        report = gates.run_gates(piece, config, styles)
        last = (piece, report)
        if not report.failed("text_fit"):
            break
    assert last is not None
    return last


# -- the batch ----------------------------------------------------------------


def plan_batch(
    batch: BatchDir,
    *,
    config: Config,
    styles: dict[str, StylePreset],
    only: list[str] | None = None,
    force: bool = False,
    carousel: bool = False,
    forced_style: str | None = None,
    framing_override: bool = False,
    reel_target_override: bool = False,
    session: LLMSession | None = None,
) -> list[PlanOutcome]:
    """Plan every locked quote not yet planned (or `only` these, or all with
    `force`). `framing_override` / `reel_target_override`: the config's
    framing / reel target replace the batch's (a `--framing` or
    `--reel-length` given to `plan`), and are written back to batch.json."""
    batch.require()
    if not batch.has_selection():
        raise ConfigError(
            f"{batch.path} has no locked quotes yet: `mcg-content select` (suggested) or "
            "`provide` first"
        )
    meta = batch.batch()
    framing, target = config.content.reel.framing, config.content.reel.target_s
    if (framing_override or reel_target_override) and (
        meta.framing != framing or meta.reel_target_s != target
    ):
        meta.framing = framing if framing_override else meta.framing
        meta.reel_target_s = target if reel_target_override else meta.reel_target_s
        batch.write_batch(meta)
    selection = batch.selection()
    quotes = selection.quotes
    unknown = sorted(set(only or []) - {q.piece_id for q in quotes})
    if unknown:
        raise ConfigError(f"no piece {unknown} in this batch")

    candidates = batch.candidates().by_number()
    tones = []
    for q in quotes:
        wanted = list(candidates[q.candidate].tone) if q.candidate in candidates else []
        wanted += [t.strip().lower() for t in meta.tone.replace(",", " ").split() if t.strip()]
        tones.append(wanted)
    history = History(Path(config.content.history.file))
    presets = choose_presets(quotes, tones, styles, history.recent_presets(), forced_style)

    todo: list[tuple[LockedQuote, str]] = []
    outcomes: dict[str, PlanOutcome] = {}
    for q, preset_id in zip(quotes, presets, strict=True):
        path = piece_path(batch.path, q.piece_id)
        if only and q.piece_id not in only:
            continue
        if path.exists() and not force and not only:
            outcomes[q.piece_id] = PlanOutcome(q.piece_id, "skipped", ["already planned"], path)
            continue
        todo.append((q, preset_id))

    if todo:
        session = session or LLMSession.from_config(config, batch.path / USAGE_FILE)

    def one(item: tuple[LockedQuote, str]) -> PlanOutcome:
        lq, preset_id = item
        preset = styles[preset_id]
        path = piece_path(batch.path, lq.piece_id)
        try:
            result = session.call(  # type: ignore[union-attr]
                stage="plan",
                label=lq.piece_id,
                system=_system(config),
                user=_user_prompt(lq, meta, preset, config, list(lq.formats)),
                schema=prompts.plan_schema(list(lq.formats), meta.framing),
                parse=lambda data: fit_and_gate(
                    lq,
                    data,
                    meta=meta,
                    preset=preset,
                    config=config,
                    styles=styles,
                    backend=session.backend,  # type: ignore[union-attr]
                    model=session.model,  # type: ignore[union-attr]
                    carousel=carousel,
                ),
            )
        except McgError as exc:
            return PlanOutcome(lq.piece_id, "error", [str(exc)])
        piece, report = result
        piece.provenance.gates = report.status
        piece.provenance.gate_notes = report.notes()
        write_piece(path, piece)
        return PlanOutcome(lq.piece_id, report.status, report.notes(), path)

    with ThreadPoolExecutor(max_workers=config.llm.workers) as pool:
        for outcome in pool.map(one, todo):
            outcomes[outcome.piece_id] = outcome
    return [outcomes[q.piece_id] for q in quotes if q.piece_id in outcomes]


def regate(
    batch: BatchDir, *, config: Config, styles: dict[str, StylePreset]
) -> list[PlanOutcome]:
    """Re-run the gates over every planned piece (after a hand edit); free."""
    from mcg_core.models.piece import list_pieces, read_piece

    out = []
    for path in list_pieces(batch.require().path):
        piece = read_piece(path)
        report = gates.run_gates(piece, config, styles)
        piece.provenance.gates = report.status
        piece.provenance.gate_notes = report.notes()
        write_piece(path, piece)
        out.append(PlanOutcome(piece.piece_id, report.status, report.notes(), path))
    return out
