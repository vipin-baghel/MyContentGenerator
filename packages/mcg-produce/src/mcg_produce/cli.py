"""`mcg-produce`: Stages 2–4, the media. PRD 7, 8, 11.2.

mcg-produce run     --batch <b> [--piece <id>] [--only post|reel] [--voice <v>]
mcg-produce regen   --batch <b> --piece <id> (--slot <slot> [--prompt "…"] | --voice <v>)
mcg-produce voices  [--sample "text"]
mcg-produce doctor  [--json]
mcg-produce styles
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from mcg_core.batchdir import BatchDir
from mcg_core.config import Config, load_config, with_overrides
from mcg_core.infra.env import load_env
from mcg_core.infra.errors import ConfigError, McgError, exit_code_for
from mcg_core.models.piece import Edit, piece_path, read_piece, write_piece
from mcg_core.styles import load_styles
from mcg_produce.comfyui.workflows import load_workflows
from mcg_produce.doctor import run_checks
from mcg_produce.runner import produce
from mcg_produce.tts import Voice


def _config(args: argparse.Namespace) -> Config:
    return with_overrides(
        load_config(args.config),
        {"comfyui.workflow": getattr(args, "workflow", None)},
    )


def _summary(produced, batch: BatchDir) -> int:
    print()
    for p in produced.pieces:
        extra = f" reel {p.reel_s:.1f}s" if p.reel_s else ""
        extra += f" · {p.slides} slide(s)" if p.slides else ""
        extra += f" · contrast ≥ {p.min_contrast:.1f}:1" if p.min_contrast else ""
        print(f"  {p.status:>7}  {p.piece_id}{extra}")
        if p.reason:
            print(f"           {p.reason}")
        for note in p.notes:
            print(f"           note: {note}")
    if produced.image_seconds:
        times = produced.image_seconds
        print(
            f"\n  ComfyUI {produced.comfyui or 'not used'} · {len(times)} images · "
            f"{sum(times) / len(times):.1f}s each on average"
        )
    done = sum(1 for p in produced.pieces if p.status == "done")
    print(
        f"\n[{'FAILED' if produced.failed else 'OK'}] {done}/{len(produced.pieces)} pieces "
        f"exported to {batch.export_dir()}"
    )
    return 1 if produced.failed else 0


def cmd_run(args: argparse.Namespace) -> int:
    config = _config(args)
    batch = BatchDir(args.batch)
    produced = produce(
        batch,
        config=config,
        styles=load_styles(),
        only=args.piece or None,
        formats=[args.only] if args.only else None,
        voice_override=args.voice,
    )
    return _summary(produced, batch)


def cmd_regen(args: argparse.Namespace) -> int:
    config = _config(args)
    batch = BatchDir(args.batch).require()
    path = piece_path(batch.path, args.piece)
    piece = read_piece(path)
    force: set[str] = set()
    if args.slot:
        force.add(args.slot)
        if args.prompt:
            _set_subject(piece, args.slot, args.prompt)
            piece.provenance.edits.append(
                Edit(what=f"{args.slot} image subject set to {args.prompt!r} by regen")
            )
        elif not args.same_seed:
            _reseed(piece, args.slot)
        write_piece(path, piece)
    if args.voice and piece.reel:
        piece.reel.voice = args.voice
        piece.provenance.edits.append(Edit(what=f"reel voice set to {args.voice} by regen"))
        write_piece(path, piece)
    if not force and not args.voice:
        raise ConfigError("regen needs --slot (an image to redraw) or --voice (a new voice)")
    produced = produce(
        batch,
        config=config,
        styles=load_styles(),
        only=[args.piece],
        force_slots={args.piece: force},
    )
    return _summary(produced, batch)


def _find_slot(piece, slot: str):
    kind, _, name = slot.partition(".")
    if kind == "post" and piece.post and name.isdigit():
        index = int(name) - 1
        if 0 <= index < len(piece.post.slides) and piece.post.slides[index].image_subject:
            return piece.post.slides[index]
    if kind == "reel" and piece.reel:
        for beat in piece.reel.beats:
            if beat.id == name and beat.image_subject:
                return beat
    raise ConfigError(
        f"{piece.piece_id} has no image slot {slot!r}; slots look like post.1 or reel.b2"
    )


def _set_subject(piece, slot: str, subject: str) -> None:
    _find_slot(piece, slot).image_subject = subject


def _reseed(piece, slot: str) -> None:
    target = _find_slot(piece, slot)
    target.seed = ((target.seed or 0) * 1103515245 + 12345) % 2**31


def cmd_voices(args: argparse.Namespace) -> int:
    config = _config(args)
    config = with_overrides(
        config,
        {"paths.kokoro_dir": args.model_dir, "tts.speed": args.speed, "tts.lang": args.lang},
    )
    voice = Voice(config)
    if args.preview:
        if not args.sample or not args.output:
            raise ConfigError("--preview requires --sample and --output")
        voice.speak(args.sample, args.output, voice=args.preview, pad=False)
        return 0
    voices = voice.voices()
    if args.sample:
        folder = Path(config.paths.workspace) / "voices"
        for v in voices:
            if args.filter and not v.startswith(tuple(args.filter.split(","))):
                continue
            voice.speak(args.sample, folder / f"{v}.wav", voice=v, pad=False)
            print(f"  {v}: {folder / (v + '.wav')}")
        return 0
    for v in voices:
        mark = "  (default)" if v == config.tts.voice else ""
        print(f"  {v}{mark}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    checks = run_checks(_config(args))
    if args.json:
        print(json.dumps([c.__dict__ for c in checks], indent=2))
    else:
        for c in checks:
            mark = "ok  " if c.ok else ("MISS" if c.required else "opt ")
            print(f"  [{mark}] {c.name}: {c.detail}")
    return 0 if all(c.ok or not c.required for c in checks) else 3


def cmd_styles(args: argparse.Namespace) -> int:
    config = _config(args)
    presets = load_styles().values()
    if args.json:
        rows = []
        for style in presets:
            row = style.model_dump(include={"id", "label", "description", "kind", "moods"})
            if style.kind == "diffusion":
                row["workflow"] = style.workflow or config.comfyui.workflow
            rows.append(row)
        print(json.dumps({"presets": rows, "workflows": sorted(load_workflows())}))
        return 0
    for s in presets:
        workflow = s.workflow or (config.comfyui.workflow if s.kind == "diffusion" else "—")
        print(f"  {s.id:<24} {s.kind:<9} {workflow:<13} moods: {', '.join(s.moods)}")
    print("\n  workflows: " + ", ".join(sorted(load_workflows())))
    return 0


def cmd_models(args):
    from mcg_produce.models import download, inventory

    config = _config(args)
    if args.download:
        download(config, args.download)
    else:
        print(json.dumps(list(inventory(config))))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mcg-produce", description=__doc__.split("\n\n")[0])
    parser.add_argument("--config")
    parser.add_argument("--log-level", default="WARNING")
    sub = parser.add_subparsers(dest="command", required=True)

    from mcg_produce.models import CATALOG

    p = sub.add_parser("models", help="list bundled model files or download a missing file")
    p.add_argument("--download", choices=sorted(CATALOG))
    p.set_defaults(func=cmd_models)

    p = sub.add_parser("run", help="make every planned piece's post and reel, and export")
    p.add_argument("--batch", required=True)
    p.add_argument("--piece", action="append")
    p.add_argument("--only", choices=["post", "reel"])
    p.add_argument("--workflow", help="ComfyUI workflow id (default comfyui.workflow)")
    p.add_argument("--voice", help="Kokoro voice for every reel in this run")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("regen", help="redraw one image, or re-voice a reel")
    p.add_argument("--batch", required=True)
    p.add_argument("--piece", required=True)
    p.add_argument("--slot", help="post.1, reel.b2, …")
    p.add_argument("--prompt", help="a new image subject for the slot (written to piece.json)")
    p.add_argument("--same-seed", action="store_true", help="redraw without a new seed")
    p.add_argument("--voice")
    p.add_argument("--workflow")
    p.set_defaults(func=cmd_regen)

    p = sub.add_parser("voices", help="list Kokoro voices, or write a sample of each")
    p.add_argument("--sample", help="text to speak in each voice")
    p.add_argument("--filter", help="voice prefixes, e.g. am_,bm_")
    p.add_argument("--preview", help="one exact voice ID to sample")
    p.add_argument("--output", type=Path, help="preview WAV file")
    p.add_argument("--model-dir")
    p.add_argument("--speed", type=float)
    p.add_argument("--lang")
    p.set_defaults(func=cmd_voices)

    p = sub.add_parser("doctor", help="check C:\\AI, ComfyUI, Kokoro, FFmpeg and fonts")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("styles", help="list style presets and workflows")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_styles)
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
