"""Stage 1 end to end against a fake backend: provide/suggest/select/plan."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from helpers import plan_reply

from mcg_content import plan as planning
from mcg_content import sourcing
from mcg_content.llm import LLMSession
from mcg_core import gates, text
from mcg_core.batchdir import BatchDir
from mcg_core.history import History, HistoryEntry
from mcg_core.infra.errors import ConfigError, ContentGenerationError
from mcg_core.models.piece import list_pieces, read_piece, write_piece
from mcg_core.styles import load_styles

QUOTE = "Discipline is choosing what you want most over what you want now."
LONG = (
    "Motivation waits for the weather to clear. Discipline walks into the rain without "
    "checking the sky, and it keeps walking long after the others have gone home to rest."
)


def session(provider, tmp_path: Path, max_calls: int = 60) -> LLMSession:
    return LLMSession(
        provider=provider,
        model="claude-sonnet-5-5",
        backend="fake",
        usage_file=tmp_path / "usage.jsonl",
        max_calls=max_calls,
    )


# -- Mode A -------------------------------------------------------------------


def test_parse_quote_lines_reads_attribution_and_skips_comments():
    quotes = sourcing.parse_quote_lines(
        "﻿# mine\nKeep going. — Marcus Aurelius\n\nDiscipline — not mood — wins\n"
    )
    assert [(q.text, q.attribution) for q in quotes] == [
        ("Keep going.", "Marcus Aurelius"),
        ("Discipline — not mood — wins", None),
    ]


def test_provide_locks_quotes_verbatim(tmp_path, config):
    batch, warnings = sourcing.provide(
        tmp_path / "b",
        [
            sourcing.split_attribution("Don’t  stop. — Seneca"),
            sourcing.split_attribution(QUOTE),
        ],
        config=config,
        formats=["post", "reel"],
        framing="light",
    )
    assert warnings == []
    locked = batch.selection().quotes
    assert locked[0].text == "Don’t stop."
    assert locked[0].attribution == "Seneca"
    assert locked[0].lock_sha256 == text.lock_hash("Don't stop.")
    assert locked[1].piece_id == "p02-discipline-is-choosing-what"


def test_provide_refuses_duplicates_and_empty(tmp_path, config):
    with pytest.raises(ConfigError, match="repeats"):
        sourcing.provide(
            tmp_path / "b",
            [sourcing.split_attribution(QUOTE), sourcing.split_attribution(QUOTE.upper())],
            config=config,
            formats=["post"],
            framing="light",
        )
    with pytest.raises(ConfigError, match="no quotes"):
        sourcing.provide(tmp_path / "c", [], config=config, formats=["post"], framing="light")


def test_provide_flags_history_repeats(tmp_path, config):
    History("history.jsonl").append(
        HistoryEntry(
            text=QUOTE, lock_sha256=text.lock_hash(QUOTE), batch_id="old", piece_id="p01"
        )
    )
    _, warnings = sourcing.provide(
        tmp_path / "b",
        [sourcing.split_attribution(QUOTE)],
        config=config,
        formats=["post"],
        framing="light",
    )
    assert warnings and "close to one used on" in warnings[0]


# -- Mode B -------------------------------------------------------------------


def candidates(*lines: str) -> dict:
    return {
        "candidates": [
            {
                "text": line,
                "angle": "why",
                "tone": ["Stoic"],
                "fits": ["post", "tiktok"],
                "cliche_risk": "low",
                "resembles_known": None,
            }
            for line in lines
        ]
    }


def test_suggest_more_select(tmp_path, config, fake_provider):
    provider = fake_provider(
        [
            candidates(
                "Line one stands alone.", "Line two — Marcus Aurelius", "Line one stands alone."
            ),
            candidates("Line three is new."),
        ]
    )
    s = session(provider, tmp_path)
    batch, added, warnings = sourcing.suggest(
        tmp_path / "b",
        config=config,
        theme="discipline",
        tone="stoic",
        audience="",
        avoid=[],
        count=3,
        formats=["post", "reel"],
        framing="light",
        session=s,
    )
    assert [c.text for c in added] == ["Line one stands alone.", "Line two"]
    assert added[1].attribution_stripped
    assert added[0].fits == ["post"] and added[0].tone == ["stoic"]
    assert any("attribution was removed" in w for w in warnings)

    more, _ = sourcing.more(batch, config=config, count=1, like=[1], note="shorter", session=s)
    assert [c.n for c in more] == [3]
    assert "Line one stands alone." in provider.requests[1]["user"]  # steered and de-duplicated
    assert "shorter" in provider.requests[1]["user"]
    assert len(batch.candidates().rounds) == 2

    selection, _ = sourcing.select(
        batch, config=config, picks=[3, 1], edits={1: "Line one, my way."}, formats=None
    )
    assert [(q.text, q.source) for q in selection.quotes] == [
        ("Line three is new.", "suggested"),
        ("Line one, my way.", "suggested_edited"),
    ]
    assert all(q.attribution is None for q in selection.quotes)
    usage = (tmp_path / "usage.jsonl").read_text().splitlines()
    assert len(usage) == 2 and json.loads(usage[0])["ok"]


def test_select_refuses_unknown_and_unpicked_edits(tmp_path, config, fake_provider):
    s = session(fake_provider([candidates("A line here.")]), tmp_path)
    batch, *_ = sourcing.suggest(
        tmp_path / "b",
        config=config,
        theme="t",
        tone="",
        audience="",
        avoid=[],
        count=1,
        formats=["post"],
        framing="light",
        session=s,
    )
    with pytest.raises(ConfigError, match="no candidate"):
        sourcing.select(batch, config=config, picks=[9], edits={}, formats=None)
    with pytest.raises(ConfigError, match="not picked"):
        sourcing.select(batch, config=config, picks=[1], edits={2: "x"}, formats=None)


def test_rejected_reply_is_repaired_then_given_up(tmp_path, config, fake_provider):
    provider = fake_provider([{"candidates": []}, {"candidates": []}, {"candidates": []}])
    with pytest.raises(ContentGenerationError, match="rejected 3 times"):
        sourcing.suggest(
            tmp_path / "b",
            config=config,
            theme="t",
            tone="",
            audience="",
            avoid=[],
            count=2,
            formats=["post"],
            framing="light",
            session=session(provider, tmp_path),
        )
    assert "REJECTED" in provider.requests[1]["user"]


def test_max_calls_stops_a_runaway(tmp_path, config, fake_provider):
    provider = fake_provider([{"candidates": []}] * 5)
    with pytest.raises(ConfigError, match="max_calls"):
        sourcing.suggest(
            tmp_path / "b",
            config=config,
            theme="t",
            tone="",
            audience="",
            avoid=[],
            count=2,
            formats=["post"],
            framing="light",
            session=session(provider, tmp_path, max_calls=2),
        )


# -- planning -----------------------------------------------------------------


def provided(tmp_path, config, quote=QUOTE, *, formats=("post", "reel"), framing="light"):
    batch, _ = sourcing.provide(
        tmp_path / "b",
        [sourcing.split_attribution(quote)],
        config=config,
        formats=list(formats),
        framing=framing,
    )
    return batch


@pytest.mark.parametrize("framing", ["none", "light", "full"])
def test_plan_inserts_the_locked_quote_itself(tmp_path, config, fake_provider, framing):
    batch = provided(tmp_path, config, LONG, framing=framing)
    provider = fake_provider([plan_reply(framing=framing)])
    outcomes = planning.plan_batch(
        batch, config=config, styles=load_styles(), session=session(provider, tmp_path)
    )
    assert outcomes[0].status in ("pass", "warn"), outcomes[0].notes
    piece = read_piece(list_pieces(batch.path)[0])
    quote_beats = [b for b in piece.reel.beats if b.role == "quote"]
    assert " ".join(b.vo for b in quote_beats) == LONG
    assert all(b.vo == b.on_screen for b in quote_beats)
    assert " ".join(s.text for s in piece.post.slides if s.role == "quote") == LONG
    roles = [b.role for b in piece.reel.beats]
    assert ("hook" in roles) == (framing != "none")
    assert ("body" in roles) == (framing == "full")
    assert piece.post.hashtags == ["#discipline", "#Mindset", "#stoic"]
    assert piece.post.slides[0].layout.emphasis in ([], ["discipline"])
    assert piece.quote.text not in json.dumps(provider.requests[0]["schema"])


def test_plan_rejects_reply_over_the_reel_cap_and_repairs(tmp_path, config, fake_provider):
    batch = provided(tmp_path, config, formats=("reel",), framing="full")
    long_body = plan_reply(framing="full", formats=("reel",), body=3)
    for line in long_body["reel"]["body"]:
        line["vo"] = "word " * 60
    provider = fake_provider([long_body, plan_reply(framing="full", formats=("reel",))])
    outcomes = planning.plan_batch(
        batch, config=config, styles=load_styles(), session=session(provider, tmp_path)
    )
    assert outcomes[0].status in ("pass", "warn")
    assert "over 55 s" in provider.requests[1]["user"]
    piece = read_piece(list_pieces(batch.path)[0])
    assert piece.reel.estimated_s <= config.reel.max_s - gates.CAP_HEADROOM_S


def test_plan_refuses_a_quote_too_long_to_speak_under_a_minute(tmp_path, config, fake_provider):
    quote = " ".join(["discipline"] * 160)
    batch = provided(tmp_path, config, quote, formats=("reel",), framing="none")
    provider = fake_provider([plan_reply(framing="none", formats=("reel",))])
    outcomes = planning.plan_batch(
        batch, config=config, styles=load_styles(), session=session(provider, tmp_path)
    )
    assert outcomes[0].status == "error"
    assert "post only" in outcomes[0].notes[0]


def test_long_quote_becomes_a_carousel(tmp_path, config, fake_provider):
    quote = " ".join(f"w{i}" for i in range(45)) + "."
    batch = provided(tmp_path, config, quote, formats=("post",))
    provider = fake_provider([plan_reply(formats=("post",))])
    planning.plan_batch(
        batch, config=config, styles=load_styles(), session=session(provider, tmp_path)
    )
    piece = read_piece(list_pieces(batch.path)[0])
    assert piece.post.kind == "carousel"
    assert piece.post.slides[0].role == "hook"
    assert piece.post.slides[-1].role == "cta"


def test_plan_skips_planned_pieces_unless_forced(tmp_path, config, fake_provider):
    batch = provided(tmp_path, config)
    provider = fake_provider([plan_reply(), plan_reply()])
    s = session(provider, tmp_path)
    planning.plan_batch(batch, config=config, styles=load_styles(), session=s)
    again = planning.plan_batch(batch, config=config, styles=load_styles(), session=s)
    assert again[0].status == "skipped"
    forced = planning.plan_batch(
        batch, config=config, styles=load_styles(), force=True, session=s
    )
    assert forced[0].status in ("pass", "warn")


def test_gates_catch_a_hand_edited_quote(tmp_path, config, fake_provider):
    batch = provided(tmp_path, config)
    planning.plan_batch(
        batch,
        config=config,
        styles=load_styles(),
        session=session(fake_provider([plan_reply()]), tmp_path),
    )
    path = list_pieces(batch.path)[0]
    piece = read_piece(path)
    piece.reel.beats[1].vo = piece.reel.beats[1].vo.replace("most", "more")
    write_piece(path, piece)
    outcome = planning.regate(BatchDir(batch.path), config=config, styles=load_styles())[0]
    assert outcome.status == "fail"
    assert any("verbatim" in n for n in outcome.notes)


def test_presets_follow_mood_and_spread(config):
    styles = load_styles()
    from mcg_core.models.batch import LockedQuote

    quotes = [
        LockedQuote(piece_id=f"p{i}", text="x", source="provided", lock_sha256="h")
        for i in range(3)
    ]
    picks = planning.choose_presets(quotes, [["gym"], ["gym"], []], styles, recent=[])
    assert picks[0] == "dark_gym"
    assert len(set(picks)) == 3
    assert (
        planning.choose_presets(quotes, [[]] * 3, styles, [], forced="paper_texture")
        == ["paper_texture"] * 3
    )
