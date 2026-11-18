"""Deterministic gates. PRD 6.7. Free, no network, no LLM.

Run at the end of `mcg-content plan`, again by `mcg-content gates` after a
hand edit, and by `mcg-produce` before it renders anything. The verbatim
gate is the one that matters most: a locked quote must appear word for word
in every slot that shows or speaks it, and nothing here ever "repairs" a
slot by asking a model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Literal

from mcg_core import layout, text
from mcg_core.config import Config
from mcg_core.models.piece import Piece, ReelPlan
from mcg_core.styles import StylePreset

Level = Literal["fail", "warn"]

#: Words of the quote one reel beat speaks and shows at most.
QUOTE_BEAT_MAX_WORDS = 14
#: Words of the quote one post slide holds at most before a carousel.
QUOTE_SLIDE_MAX_WORDS = 30
#: The shortest a beat may last, by role (PRD 8.2).
MIN_BEAT_S = {"hook": 1.6, "body": 1.2, "quote": 1.2, "cta": 1.2}
#: Headroom the plan keeps under the reel cap for TTS running slow (PRD 6.7).
CAP_HEADROOM_S = 4.0
HASHTAG = re.compile(r"^#[^\W_][\w]*$", re.UNICODE)


@dataclass
class Finding:
    gate: str
    level: Level
    message: str


@dataclass
class GateReport:
    findings: list[Finding] = field(default_factory=list)

    def add(self, gate: str, level: Level, message: str) -> None:
        self.findings.append(Finding(gate, level, message))

    @property
    def status(self) -> Literal["pass", "warn", "fail"]:
        levels = {f.level for f in self.findings}
        if "fail" in levels:
            return "fail"
        return "warn" if levels else "pass"

    def failed(self, gate: str | None = None) -> list[Finding]:
        return [f for f in self.findings if f.level == "fail" and gate in (None, f.gate)]

    def notes(self) -> list[str]:
        return [f"{f.level}: {f.gate}: {f.message}" for f in self.findings]


def load_banned_phrases(path: str | Path = "") -> list[str]:
    if path:
        raw = Path(path).read_text(encoding="utf-8-sig")
    else:
        raw = (resources.files("mcg_core") / "data" / "banned_phrases.txt").read_text(
            encoding="utf-8"
        )
    return [
        ln.strip().lower() for ln in raw.splitlines() if ln.strip() and not ln.startswith("#")
    ]


# -- estimates ----------------------------------------------------------------


def estimate_beat_s(beat_role: str, vo: str, config: Config) -> float:
    wpm = config.content.reel.words_per_minute
    speech = text.word_count(vo) / wpm * 60.0
    pad = (config.tts.lead_in_ms + config.tts.tail_out_ms) / 1000.0
    return max(speech + pad, MIN_BEAT_S.get(beat_role, 1.2))


def estimate_reel_s(reel: ReelPlan, config: Config) -> float:
    """The reel's runtime from word counts: every beat back to back, then
    the end hold. Voice lines never overlap; a crossfade is visual, at the
    start of the next beat (`mcg_produce.reel.timeline`), so it shortens
    nothing."""
    beats = [estimate_beat_s(b.role, b.vo, config) for b in reel.beats]
    return round(sum(beats) + config.reel.end_hold_s, 2)


# -- the gates ----------------------------------------------------------------


def verbatim(piece: Piece, report: GateReport) -> None:
    quote = piece.quote.text
    if text.lock_hash(quote) != piece.quote.lock_sha256:
        report.add(
            "verbatim", "fail", "quote.text no longer matches the hash it was locked with"
        )
    if piece.post:
        parts = [s.text for s in piece.post.slides if s.role == "quote"]
        if not parts:
            report.add("verbatim", "fail", "the post has no quote slide")
        elif not text.same_text(quote, " ".join(parts)):
            report.add(
                "verbatim", "fail", "the post's quote slides do not hold the locked quote"
            )
    if piece.reel:
        beats = [b for b in piece.reel.beats if b.role == "quote"]
        if not beats:
            report.add("verbatim", "fail", "the reel has no quote beat")
        else:
            if not text.same_text(quote, " ".join(b.vo for b in beats)):
                report.add(
                    "verbatim", "fail", "the reel's quote voiceover is not the locked quote"
                )
            if not text.same_text(quote, " ".join(b.on_screen for b in beats)):
                report.add("verbatim", "fail", "the reel's quote text is not the locked quote")


def caption_and_hashtags(
    caption: str, hashtags: list[str], where: str, config: Config, report: GateReport
) -> None:
    cap = config.content.caption
    full = compose_caption(caption, hashtags)
    if len(full) > cap.max_chars:
        report.add(
            "caption_length",
            "fail",
            f"{where}: caption and hashtags are {len(full)} characters (max {cap.max_chars})",
        )
    if len(hashtags) > cap.max_hashtags:
        report.add(
            "hashtags", "warn", f"{where}: {len(hashtags)} hashtags (max {cap.max_hashtags})"
        )
    bad = [h for h in hashtags if not HASHTAG.match(h)]
    if bad:
        report.add("hashtags", "fail", f"{where}: not hashtags: {', '.join(bad)}")
    lowered = [h.lower() for h in hashtags]
    if len(set(lowered)) != len(lowered):
        report.add("hashtags", "warn", f"{where}: duplicate hashtags")


def compose_caption(caption: str, hashtags: list[str]) -> str:
    """The caption as pasted into Instagram: body, a blank line, hashtags."""
    body = caption.strip()
    return f"{body}\n\n{' '.join(hashtags)}" if hashtags else body


def reel_rules(reel: ReelPlan, config: Config, report: GateReport) -> None:
    limit = config.content.reel.max_words_on_screen
    for beat in reel.beats:
        if beat.role != "quote" and text.word_count(beat.on_screen) > limit:
            report.add(
                "on_screen_length",
                "fail",
                f"beat {beat.id}: on-screen text has {text.word_count(beat.on_screen)} words "
                f"(max {limit})",
            )
        if beat.role == "quote" and text.word_count(beat.vo) > QUOTE_BEAT_MAX_WORDS:
            report.add(
                "on_screen_length",
                "fail",
                f"beat {beat.id}: quote beat holds more than {QUOTE_BEAT_MAX_WORDS} words",
            )
    estimate = estimate_reel_s(reel, config)
    cap = config.reel.max_s - CAP_HEADROOM_S
    if estimate > cap:
        report.add(
            "reel_duration_estimate",
            "fail",
            f"estimated {estimate:.1f} s, over {cap:.0f} s (the {config.reel.max_s:.0f} s cap "
            f"less {CAP_HEADROOM_S:.0f} s headroom)",
        )
    elif abs(estimate - reel.target_s) > 0.2 * reel.target_s:
        report.add(
            "reel_duration_estimate",
            "warn",
            f"estimated {estimate:.1f} s against a {reel.target_s:.0f} s target",
        )


def attribution(piece: Piece, report: GateReport) -> None:
    if piece.quote.source != "provided" and piece.quote.attribution:
        report.add("attribution", "fail", "a suggested quote carries an attribution")


def banned(piece: Piece, phrases: list[str], report: GateReport) -> None:
    texts: list[tuple[str, str]] = []
    if piece.post:
        texts.append(("post caption", piece.post.caption))
        texts += [
            (f"post {s.role} slide", s.text) for s in piece.post.slides if s.role != "quote"
        ]
    if piece.reel:
        texts.append(("reel caption", piece.reel.caption))
        texts += [(f"beat {b.id}", b.vo) for b in piece.reel.beats if b.role != "quote"]
    for where, body in texts:
        lowered = text.comparable(body).lower()
        hits = [p for p in phrases if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", lowered)]
        if hits:
            report.add("banned_phrases", "warn", f"{where}: {', '.join(hits)}")


def text_fit(piece: Piece, style: StylePreset, config: Config, report: GateReport) -> None:
    """Every text block fits its box at or above the minimum size (PRD 7.3)."""
    font = layout.font_path(config, style.type.font)
    if piece.post:
        for i, slide in enumerate(piece.post.slides, 1):
            box = layout.post_text_box(
                piece.post.size, with_attribution=bool(slide.attribution)
            )
            drawn = display_text(slide.text, slide.role, style)
            if not layout.fit_text(
                drawn,
                font,
                box.w,
                box.h,
                max_px=config.post.max_font_px,
                min_px=config.post.min_font_px,
            ):
                report.add(
                    "text_fit",
                    "fail",
                    f"post slide {i} does not fit at {config.post.min_font_px}px",
                )
    if piece.reel:
        box = layout.reel_text_box(config)
        for beat in piece.reel.beats:
            drawn = display_text(beat.on_screen, beat.role, style)
            if not layout.fit_text(
                drawn,
                font,
                box.w,
                box.h,
                max_px=config.reel.max_font_px,
                min_px=config.reel.min_font_px,
            ):
                report.add(
                    "text_fit",
                    "fail",
                    f"beat {beat.id} does not fit at {config.reel.min_font_px}px",
                )
        cover = layout.cover_text_box(config)
        accent = layout.font_path(config, "accent")
        if not layout.fit_text(
            piece.reel.cover.text.upper(),
            accent,
            cover.w,
            cover.h,
            max_px=180,
            min_px=config.reel.min_font_px,
        ):
            report.add("text_fit", "fail", "the reel cover text does not fit")


def display_text(body: str, role: str, style: StylePreset) -> str:
    """The text as drawn. Upper case is a style for hooks and CTAs only:
    a quote is always drawn exactly as locked (PRD G2)."""
    if role != "quote" and style.type.case == "upper":
        return body.upper()
    return body


def run_gates(
    piece: Piece,
    config: Config,
    styles: dict[str, StylePreset],
    banned_phrases: list[str] | None = None,
) -> GateReport:
    report = GateReport()
    verbatim(piece, report)
    attribution(piece, report)
    style = styles.get(piece.style_preset)
    if style is None:
        report.add("style", "fail", f"unknown style preset {piece.style_preset!r}")
    if piece.post:
        caption_and_hashtags(piece.post.caption, piece.post.hashtags, "post", config, report)
    if piece.reel:
        caption_and_hashtags(piece.reel.caption, piece.reel.hashtags, "reel", config, report)
        reel_rules(piece.reel, config, report)
    phrases = (
        load_banned_phrases(config.content.banned_phrases_file)
        if banned_phrases is None
        else banned_phrases
    )
    banned(piece, phrases, report)
    if style is not None:
        text_fit(piece, style, config, report)
    return report
