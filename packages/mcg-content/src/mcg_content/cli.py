"""`mcg-content`: Stage 1, the words. PRD 6.1, 11.

mcg-content provide  --quote "…" [--file quotes.txt] -o <batch>
mcg-content suggest  --theme "…" [--tone stoic] [--count 12] -o <batch>
mcg-content more     <batch> [--like 3,7] [--count 6] [--note "…"]
mcg-content select   <batch> --pick 2,5,7 [--edit 5="…"]
mcg-content plan     <batch> [--piece <id>] [--force]
mcg-content gates    <batch>
mcg-content show     <batch> [--what candidates|selection|pieces|usage] [--json]
mcg-content providers [--json]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from mcg_content import plan as planning
from mcg_content import sourcing
from mcg_content.llm import USAGE_FILE
from mcg_content.providers.llm.readiness import describe_providers
from mcg_core.batchdir import BatchDir
from mcg_core.config import Config, load_config, with_overrides
from mcg_core.infra.env import load_env
from mcg_core.infra.errors import ConfigError, McgError, exit_code_for
from mcg_core.models.piece import list_pieces, read_piece
from mcg_core.styles import load_styles

log = logging.getLogger("mcg_content")


def _numbers(raw: str | None) -> list[int]:
    if not raw:
        return []
    try:
        return [int(x) for x in raw.replace(" ", "").split(",") if x]
    except ValueError:
        raise ConfigError(f"expected numbers like 2,5,7, got {raw!r}") from None


def _formats(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    out = [f.strip() for f in raw.split(",") if f.strip()]
    bad = [f for f in out if f not in ("post", "reel")]
    if bad or not out:
        raise ConfigError(f"--formats takes post, reel or post,reel; got {raw!r}")
    return out


def _config(args: argparse.Namespace) -> Config:
    config = load_config(args.config)
    return with_overrides(
        config,
        {
            "llm.provider": getattr(args, "provider", None),
            "llm.model": getattr(args, "model", None),
            "llm.effort": getattr(args, "effort", None),
            "content.reel.target_s": getattr(args, "reel_length", None),
            "content.reel.framing": getattr(args, "framing", None),
        },
    )


def _print_candidates(candidates, *, out=print) -> None:
    for c in candidates:
        flags = []
        if c.cliche_risk == "high":
            flags.append("cliché risk high")
        if c.resembles_known:
            flags.append(f"resembles: {c.resembles_known}")
        if c.history_match:
            flags.append(f"used {c.history_match.used_on}")
        if c.attribution_stripped:
            flags.append("attribution removed")
        fits = "/".join(c.fits) or "?"
        tones = ", ".join(c.tone)
        out(f"  {c.n:>3}. {c.text}")
        out(f"       [{fits}] {tones}" + (f"  ⚑ {'; '.join(flags)}" if flags else ""))


def cmd_provide(args: argparse.Namespace) -> int:
    config = _config(args)
    quotes = [sourcing.split_attribution(q, args.attribution) for q in args.quote or []]
    if args.file:
        quotes += sourcing.parse_quote_lines(Path(args.file).read_text(encoding="utf-8-sig"))
    output = Path(args.output or Path("batches") / sourcing.default_batch_id("quotes"))
    batch, warnings = sourcing.provide(
        output,
        quotes,
        config=config,
        formats=_formats(args.formats) or list(config.content.formats),
        framing=config.content.reel.framing,
    )
    for w in warnings:
        print(f"  ! {w}")
    selection = batch.selection()
    for q in selection.quotes:
        who = f"  — {q.attribution}" if q.attribution else ""
        print(f"  locked {q.piece_id}: {q.text}{who}")
    print(
        f"\n[OK] {batch.path} — {len(selection.quotes)} quotes locked. "
        f"Next: mcg-content plan {batch.path}"
    )
    return 0


def cmd_suggest(args: argparse.Namespace) -> int:
    config = _config(args)
    output = Path(args.output or Path("batches") / sourcing.default_batch_id(args.theme))
    batch, added, warnings = sourcing.suggest(
        output,
        config=config,
        theme=args.theme,
        tone=args.tone or "",
        audience=args.audience or "",
        avoid=[a.strip() for a in (args.avoid or "").split(",") if a.strip()],
        count=args.count or config.content.candidates,
        formats=_formats(args.formats) or list(config.content.formats),
        framing=config.content.reel.framing,
    )
    print(f"Candidates ({config.llm.provider}):")
    _print_candidates(added)
    for w in warnings:
        print(f"  ! {w}")
    print(
        f"\n[OK] {batch.path}/candidates.json — pick with: "
        f"mcg-content select {batch.path} --pick 1,4,7"
    )
    return 0


def cmd_more(args: argparse.Namespace) -> int:
    config = _config(args)
    batch = BatchDir(args.batch)
    added, warnings = sourcing.more(
        batch,
        config=config,
        count=args.count or 6,
        like=_numbers(args.like),
        note=args.note or "",
    )
    _print_candidates(added)
    for w in warnings:
        print(f"  ! {w}")
    print(f"\n[OK] {len(added)} more in {batch.path}/candidates.json")
    return 0


def _edits(raw: list[str] | None) -> dict[int, str]:
    out: dict[int, str] = {}
    for item in raw or []:
        number, sep, body = item.partition("=")
        if not sep or not number.strip().isdigit():
            raise ConfigError(f'--edit takes N="new text", got {item!r}')
        out[int(number)] = body
    return out


def cmd_select(args: argparse.Namespace) -> int:
    config = _config(args)
    batch = BatchDir(args.batch)
    selection, warnings = sourcing.select(
        batch,
        config=config,
        picks=_numbers(args.pick),
        edits=_edits(args.edit),
        formats=_formats(args.formats),
    )
    for w in warnings:
        print(f"  ! {w}")
    for q in selection.quotes:
        mark = " (edited)" if q.source == "suggested_edited" else ""
        print(f"  locked {q.piece_id}{mark}: {q.text}")
    print(f"\n[OK] {len(selection.quotes)} quotes locked. Next: mcg-content plan {batch.path}")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    config = _config(args)
    batch = BatchDir(args.batch)
    outcomes = planning.plan_batch(
        batch,
        config=config,
        styles=load_styles(),
        only=args.piece or None,
        force=args.force,
        carousel=args.carousel,
        forced_style=args.style,
        framing_override=args.framing is not None,
        reel_target_override=args.reel_length is not None,
    )
    return _report(outcomes, batch, verb="planned")


def cmd_gates(args: argparse.Namespace) -> int:
    config = _config(args)
    batch = BatchDir(args.batch)
    outcomes = planning.regate(batch, config=config, styles=load_styles())
    return _report(outcomes, batch, verb="checked")


def _report(outcomes, batch: BatchDir, *, verb: str) -> int:
    worst = 0
    for o in outcomes:
        print(f"  {o.status:>7}  {o.piece_id}")
        for note in o.notes:
            print(f"           {note}")
        if o.status in ("fail", "error"):
            worst = 1
    done = sum(1 for o in outcomes if o.status in ("pass", "warn"))
    print(
        f"\n[{'OK' if not worst else 'FAILED'}] {done}/{len(outcomes)} pieces {verb} "
        f"in {batch.path}"
    )
    if done and not worst:
        print(f"Review pieces/*/piece.json, then: mcg-produce run --batch {batch.path}")
    return worst


def cmd_show(args: argparse.Namespace) -> int:
    batch = BatchDir(args.batch).require()
    what = args.what
    if what == "candidates":
        data = batch.candidates()
        if args.json:
            print(data.model_dump_json(indent=2))
        else:
            _print_candidates(data.candidates)
    elif what == "selection":
        data = batch.selection()
        if args.json:
            print(data.model_dump_json(indent=2))
        else:
            for q in data.quotes:
                print(f"  {q.piece_id}: {q.text}")
    elif what == "pieces":
        pieces = [read_piece(p) for p in list_pieces(batch.path)]
        if args.json:
            print(
                json.dumps(
                    [p.model_dump(mode="json") for p in pieces], indent=2, ensure_ascii=False
                )
            )
        else:
            for p in pieces:
                reel = (
                    f" reel ~{p.reel.estimated_s:.0f}s/{len(p.reel.beats)} beats"
                    if p.reel
                    else ""
                )
                post = f" post {p.post.kind}/{len(p.post.slides)}" if p.post else ""
                print(
                    f"  {p.provenance.gates:>5}  {p.piece_id}  [{p.style_preset}]{post}{reel}"
                )
    elif what == "usage":
        path = batch.path / USAGE_FILE
        rows = (
            [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()]
            if path.is_file()
            else []
        )
        totals = {
            "calls": len(rows),
            "failed": sum(1 for r in rows if not r.get("ok")),
            "input_tokens": sum(r.get("input_tokens", 0) for r in rows),
            "output_tokens": sum(r.get("output_tokens", 0) for r in rows),
            "reported_cost_usd": round(sum(r.get("reported_cost_usd", 0) for r in rows), 4),
        }
        print(
            json.dumps(totals, indent=2)
            if args.json
            else "\n".join(f"  {k}: {v}" for k, v in totals.items())
        )
    return 0


def cmd_providers(args: argparse.Namespace) -> int:
    entries = describe_providers()
    if args.json:
        print(json.dumps(entries, indent=2))
        return 0
    for e in entries:
        mark = "ready" if e["ready"] else "not ready"
        default = " (default)" if e["default"] else ""
        print(f"  {e['name']}{default}: {mark} — {e['detail']}")
        print(f"      bills {e['bills']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mcg-content", description=__doc__.split("\n\n")[0])
    parser.add_argument("--config", help="config file (default: config/mcg.yaml if present)")
    parser.add_argument("--log-level", default="WARNING")
    sub = parser.add_subparsers(dest="command", required=True)

    def llm_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--provider", choices=["claude_cli", "antigravity_cli", "codex_cli"])
        p.add_argument("--model")
        p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])

    p = sub.add_parser("provide", help="Mode A: lock your exact quotes")
    p.add_argument(
        "--quote", action="append", help="a quote, exactly as it should appear (repeatable)"
    )
    p.add_argument("--file", help="one quote per line; '— Name' at the end is the attribution")
    p.add_argument("--attribution", help="attribution for every --quote")
    p.add_argument("--formats", help="post, reel or post,reel")
    p.add_argument("--framing", choices=["none", "light", "full"])
    p.add_argument("--reel-length", type=float, help="reel target seconds (15–55)")
    p.add_argument("-o", "--output", help="batch folder")
    p.set_defaults(func=cmd_provide)

    p = sub.add_parser("suggest", help="Mode B: have the LLM write candidate quotes")
    p.add_argument("--theme", required=True)
    p.add_argument("--tone")
    p.add_argument("--audience")
    p.add_argument("--avoid", help="comma-separated words or ideas to avoid")
    p.add_argument("--count", type=int)
    p.add_argument("--formats")
    p.add_argument("--framing", choices=["none", "light", "full"])
    p.add_argument("--reel-length", type=float)
    p.add_argument("-o", "--output")
    llm_flags(p)
    p.set_defaults(func=cmd_suggest)

    p = sub.add_parser("more", help="another round of candidates")
    p.add_argument("batch")
    p.add_argument("--like", help="candidate numbers to riff on, e.g. 3,7")
    p.add_argument("--count", type=int)
    p.add_argument("--note", help="direction for this round")
    llm_flags(p)
    p.set_defaults(func=cmd_more)

    p = sub.add_parser("select", help="lock the candidates to produce")
    p.add_argument("batch")
    p.add_argument("--pick", required=True, help="candidate numbers, e.g. 2,5,7")
    p.add_argument("--edit", action="append", help='N="your wording" (repeatable)')
    p.add_argument("--formats")
    p.set_defaults(func=cmd_select)

    p = sub.add_parser("plan", help="write captions, scripts and image prompts per piece")
    p.add_argument("batch")
    p.add_argument("--piece", action="append", help="plan only this piece (repeatable)")
    p.add_argument("--force", action="store_true", help="re-plan pieces already planned")
    p.add_argument("--carousel", action="store_true", help="make every post a carousel")
    p.add_argument("--style", help="put every piece on this style preset")
    p.add_argument("--framing", choices=["none", "light", "full"])
    p.add_argument("--reel-length", type=float)
    llm_flags(p)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("gates", help="re-run the gates after editing piece.json; free")
    p.add_argument("batch")
    p.set_defaults(func=cmd_gates)

    p = sub.add_parser("show", help="print a batch's records")
    p.add_argument("batch")
    p.add_argument(
        "--what", choices=["candidates", "selection", "pieces", "usage"], default="pieces"
    )
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("providers", help="which LLM backends work now; free, no network")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_providers)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=args.log_level.upper(), format="%(levelname)s %(name)s: %(message)s"
    )
    load_env()
    try:
        return args.func(args)
    except McgError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exit_code_for(exc)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
