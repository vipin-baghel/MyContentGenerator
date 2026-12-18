"""`mnp-produce`: Stages 2-4 against a story bundle. PRD 11.3.

    mnp-produce validate --story stories/x/             every pre-flight check
    mnp-produce estimate --story stories/x/             cost, time, disk; no API call
    mnp-produce run      --story stories/x/ --dry-run   the plan, refused as a run would be

Being built in stages: `run` without `--dry-run` refuses until the stages it
would run exist.

Conventions shared with `mnp-story`: an argument is taken as typed (no
`~`/`$VAR`/glob expansion on Windows); `--json` output is the whole of stdout,
written with `json.dumps`; every failure ends in its exit code (PRD 10.1),
as a JSON error object under `--json`; and every rendering is redacted.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer
from mnp_core.infra.env import load_env
from mnp_core.infra.errors import ConfigError, MnpError, exit_code_for
from mnp_core.infra.help_text import LiteralHelpTyper
from mnp_core.infra.redaction import Redactor
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from mnp_produce import __version__
from mnp_produce.config import ProduceConfig, load_config
from mnp_produce.estimate import Estimate
from mnp_produce.preflight import Preflight, run_preflight
from mnp_produce.project import default_project_dir
from mnp_produce.state import STAGES


def _force_utf8_output() -> None:
    """A Windows console defaults to cp1252: chapter titles and the dashes in
    these pages come out as `?` or raise. Set the streams' encoding once, as
    mnp-story does, instead of policing every string."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


_force_utf8_output()


class _LiteralArgs(LiteralHelpTyper):
    """The console script, with every argument taken as typed: Click expands
    `~`, `$VAR`, `%VAR%` and globs on Windows unless told not to, and a path
    given on the command line is not a pattern (mnp-story takes the same
    care). Its help is shown as typed too (`LiteralHelpTyper`)."""

    def __call__(self, *args, **kwargs):
        kwargs.setdefault("windows_expand_args", False)
        return super().__call__(*args, **kwargs)


#: The version of every `--json` payload (and error object) this CLI prints.
#: Bumped when a field changes meaning, so a reader (mnp-web) refuses a shape
#: it does not know rather than misreading it.
SCHEMA_VERSION = 1

app = _LiteralArgs(
    add_completion=False,
    no_args_is_help=True,
    help="Stages 2-4: narrate, illustrate and render a story bundle.",
)

console = Console(stderr=False, highlight=False)


@app.callback()
def main() -> None:
    """Load `.env` once, before any command reads the environment (PRD 3.1)."""
    load_env()


# -- shared options ---------------------------------------------------------------------

StoryOpt = Annotated[Path, typer.Option("--story", help="A validated story bundle.")]
ConfigOpt = Annotated[
    Path | None, typer.Option("--config", help="YAML overriding the defaults (PRD 3.3).")
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Print one JSON object on stdout.")]
TTSOpt = Annotated[
    str | None, typer.Option("--tts-provider", help="elevenlabs | kokoro. [default: config]")
]
ImageOpt = Annotated[
    str | None, typer.Option("--image-provider", help="Image provider. [default: config]")
]
VoiceOpt = Annotated[
    str | None,
    typer.Option("--voice-id", help="The ElevenLabs voice. [default: ELEVENLABS_VOICE_ID]"),
]
ScenesPerImageOpt = Annotated[
    int | None, typer.Option("--scenes-per-image", help="Hold one image across N scenes.")
]
NoTitleCardsOpt = Annotated[bool, typer.Option("--no-title-cards", help="Omit title cards.")]
NoMergeOpt = Annotated[
    bool, typer.Option("--no-merge", "--chapters-only", help="Emit chapters only.")
]
TransitionsOpt = Annotated[
    str | None, typer.Option("--transitions", help="none | crossfade. [default: crossfade]")
]
BurnSubsOpt = Annotated[
    bool, typer.Option("--burn-subs", help="Burn captions into the picture (re-encodes).")
]
MotionOpt = Annotated[
    bool,
    typer.Option("--motion", help="AI motion clips for chosen scenes (paid; motion.* config)."),
]
MaxCostOpt = Annotated[
    float | None, typer.Option("--max-cost", help="Hard USD ceiling; 0 = unlimited.")
]
Non169Opt = Annotated[
    bool, typer.Option("--allow-non-16-9", help="Bypass the aspect-ratio invariant.")
]


def _flags(**given: object) -> dict[str, object]:
    return {k: v for k, v in given.items() if v is not None}


def _redactor() -> Redactor:
    return Redactor.from_env()


def _fail(exc: MnpError, *, as_json: bool) -> None:
    from mnp_core.infra.logs import emit

    code = exit_code_for(exc)
    message = _redactor().redact(str(exc))
    # Under --log-json the supervising program reads why it ended here; a
    # no-op otherwise.
    emit(
        "run.error",
        f"{type(exc).__name__}: {message}",
        error=type(exc).__name__,
        detail=message,
        exit_code=code,
    )
    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "error": type(exc).__name__,
                    "detail": message,
                    "exit_code": code,
                },
                ensure_ascii=False,
            )
        )
    else:
        console.print(f"[bold red]error[/] {type(exc).__name__}: {escape(message)}")
    raise typer.Exit(code)


def _print_json(payload: dict) -> None:
    payload = {"schema_version": SCHEMA_VERSION, **payload}
    print(
        json.dumps(_redactor().redact_obj(payload), indent=2, ensure_ascii=False, default=str)
    )


def _stages(only: str | None, skip: str | None) -> tuple[str, ...]:
    def parse(spec: str, flag: str) -> list[str]:
        names = [s.strip() for s in spec.split(",") if s.strip()]
        unknown = [n for n in names if n not in STAGES]
        if unknown:
            raise ConfigError(
                f"{flag}: unknown stage {', '.join(unknown)} (one of {', '.join(STAGES)})"
            )
        return names

    chosen = parse(only, "--only") if only else list(STAGES)
    if skip:
        dropped = set(parse(skip, "--skip"))
        chosen = [s for s in chosen if s not in dropped]
    return tuple(s for s in STAGES if s in chosen)


# -- rendering --------------------------------------------------------------------------


def _usd(value: float) -> str:
    return f"${value:,.2f}"


def _hms(seconds: float) -> str:
    seconds = round(seconds)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"


def _show_checks(pre: Preflight) -> None:
    table = Table(show_header=False, box=None, pad_edge=False)
    for check in pre.checks:
        mark = (
            "[green]ok[/]"
            if check.ok
            else ("[red]FAIL[/]" if check.fatal else "[yellow]warn[/]")
        )
        table.add_row(mark, escape(check.name), escape(check.detail))
    console.print(table)


def _show_estimate(est: Estimate) -> None:
    table = Table(title=None, box=None, pad_edge=False)
    table.add_column("stage")
    table.add_column("count", justify="right")
    table.add_column("cost", justify="right")
    table.add_column("basis")
    for line in est.lines:
        table.add_row(line.stage, f"{line.count:,} {line.unit}", _usd(line.usd), line.basis)
    table.add_row("total", "", _usd(est.total_usd), "")
    console.print(table)
    times = ", ".join(f"{k} {_hms(v)}" for k, v in est.seconds.items())
    console.print(f"time   about {_hms(est.total_s)} ({times}) — projected, not measured")
    gb = 1024**3
    console.print(
        f"disk   peak about {est.disk_bytes['peak'] / gb:.1f} GB, deliverables "
        f"{est.disk_bytes['deliverables'] / gb:.1f} GB"
    )
    d = est.duration
    if d is not None:
        console.print(
            f"length narration {_hms(d.narration_s)} + overhead {d.overhead_s:+.0f} s = "
            f"{_hms(d.final_s)} (target {_hms(d.target_s)}, {d.delta:+.1%})"
        )
    for line in est.lines:
        if line.note:
            console.print(f"note   {line.stage}: {escape(line.note)}")


# -- commands ---------------------------------------------------------------------------


def _config(config: Path | None, flags: dict, allow_non_16_9: bool) -> ProduceConfig:
    return load_config(config, flags=flags, allow_non_16_9=allow_non_16_9)


@app.command()
def estimate(
    story: StoryOpt,
    config: ConfigOpt = None,
    tts_provider: TTSOpt = None,
    image_provider: ImageOpt = None,
    scenes_per_image: ScenesPerImageOpt = None,
    no_title_cards: NoTitleCardsOpt = False,
    no_merge: NoMergeOpt = False,
    transitions: TransitionsOpt = None,
    burn_subs: BurnSubsOpt = False,
    motion: MotionOpt = False,
    keep_work: Annotated[
        bool, typer.Option("--keep-work", help="Size disk for 05_work kept.")
    ] = False,
    allow_non_16_9: Non169Opt = False,
    as_json: JsonOpt = False,
) -> None:
    """Cost, time and disk for producing a bundle. No API call."""
    from mnp_produce.bundle_reader import read_bundle
    from mnp_produce.estimate import estimate as estimate_bundle

    try:
        cfg = _config(
            config,
            _flags(
                tts_provider=tts_provider,
                image_provider=image_provider,
                scenes_per_image=scenes_per_image,
                no_title_cards=no_title_cards,
                no_merge=no_merge,
                transitions=transitions,
                burn_subs=burn_subs or None,
                motion=motion or None,
            ),
            allow_non_16_9,
        )
        bundle = read_bundle(story)
        found = estimate_bundle(
            bundle.script,
            cfg,
            tolerance=bundle.duration_tolerance,
            keep_work=keep_work,
        )
    except MnpError as exc:
        _fail(exc, as_json=as_json)
        return
    if as_json:
        _print_json(
            {
                "bundle_id": bundle.bundle_id,
                "verdict": bundle.verdict,
                "estimate": found.as_dict(),
            }
        )
        return
    console.print(
        f"[bold]{escape(bundle.script.title)}[/]  {escape(bundle.bundle_id)} · verdict "
        f"{bundle.verdict}"
    )
    _show_estimate(found)


@app.command()
def validate(
    story: StoryOpt,
    config: ConfigOpt = None,
    tts_provider: TTSOpt = None,
    image_provider: ImageOpt = None,
    voice_id: VoiceOpt = None,
    output: Annotated[
        Path | None, typer.Option("-o", "--output", help="Where the project would go.")
    ] = None,
    allow_non_16_9: Non169Opt = False,
    as_json: JsonOpt = False,
) -> None:
    """Check the bundle, config, FFmpeg, providers and free disk. No API call."""
    try:
        cfg = _config(
            config,
            _flags(tts_provider=tts_provider, image_provider=image_provider),
            allow_non_16_9,
        )
    except MnpError as exc:
        _fail(exc, as_json=as_json)
        return
    where = output or Path(cfg.project.project_root)
    pre = run_preflight(story, cfg, stages=STAGES, project_dir=where, voice=voice_id)
    if as_json:
        _print_json({"ok": not pre.fatal, "checks": [c.as_dict() for c in pre.checks]})
    else:
        _show_checks(pre)
    if pre.fatal:
        error = pre.fatal[0].error
        assert error is not None
        raise typer.Exit(exit_code_for(error))


def _interactive() -> bool:
    """Whether somebody is at a terminal to answer `Continue?`."""
    return sys.stdin.isatty()


def _events(log_json: bool):
    """The progress callback: JSON events on stderr under `--log-json` (what a
    supervising program reads, PRD 12), else a few plain lines."""
    import logging

    from mnp_core.infra.logs import EVENT_LOGGER, JsonFormatter, emit, enable_events
    from mnp_core.infra.redaction import RedactingFilter

    if log_json:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
        handler.addFilter(RedactingFilter(_redactor()))
        logger = logging.getLogger(EVENT_LOGGER)
        logger.addHandler(handler)
        logger.propagate = False
        enable_events(True)

        def report(event: str, fields: dict) -> None:
            emit(event, **fields)

        return report

    def show(event: str, fields: dict) -> None:
        if event == "stage":
            console.print(f"[bold]{fields['stage']}[/] {fields['status']}")
        elif event == "tts_chapter":
            console.print(f"  narrated {escape(fields['chapter_id'])}")
        elif event == "chapter_rendered":
            console.print(
                f"  rendered {escape(fields['chapter_id'])} ({_hms(fields['duration_s'])})"
            )
        elif event == "chapter_published":
            console.print(f"  published {escape(fields['chapter_id'])}")
        elif event == "merged":
            console.print(f"  merged {escape(fields['path'])}")

    return show


@app.command()
def run(
    story: StoryOpt,
    output: Annotated[
        Path | None,
        typer.Option("-o", "--output", "--project", help="Project dir. [default: derived]"),
    ] = None,
    config: ConfigOpt = None,
    no_timestamp: Annotated[
        bool, typer.Option("--no-timestamp", help="No timestamp suffix.")
    ] = False,
    resume: Annotated[
        bool, typer.Option("--resume", help="Continue an existing project.")
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help="Proceed through what a change invalidates.")
    ] = False,
    only: Annotated[
        str | None, typer.Option("--only", help="tts,characters,images,motion,assembly")
    ] = None,
    skip: Annotated[str | None, typer.Option("--skip", help="Stages to bypass.")] = None,
    chapters: Annotated[
        str | None, typer.Option("--chapters", help="Chapters, e.g. 1-3,7 or ch_04.")
    ] = None,
    scenes: Annotated[
        str | None, typer.Option("--scenes", help="Scene ids or ranges, e.g. 0004-0010.")
    ] = None,
    tts_provider: TTSOpt = None,
    image_provider: ImageOpt = None,
    voice_id: VoiceOpt = None,
    scenes_per_image: ScenesPerImageOpt = None,
    no_title_cards: NoTitleCardsOpt = False,
    no_merge: NoMergeOpt = False,
    transitions: TransitionsOpt = None,
    burn_subs: BurnSubsOpt = False,
    motion: MotionOpt = False,
    no_loudnorm: Annotated[
        bool, typer.Option("--no-loudnorm", help="Skip the loudness pass.")
    ] = False,
    allow_missing_refs: Annotated[
        bool, typer.Option("--allow-missing-refs", help="A failed sheet is a warning.")
    ] = False,
    review_characters: Annotated[
        bool, typer.Option("--review-characters", help="Stop after the reference sheets.")
    ] = False,
    max_cost: MaxCostOpt = None,
    keep_work: Annotated[
        bool, typer.Option("--keep-work", help="Keep 05_work after success.")
    ] = False,
    allow_non_16_9: Non169Opt = False,
    yes: Annotated[bool, typer.Option("--yes", help="Skip the pre-run confirmation.")] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Plan and estimate only; no API call.")
    ] = False,
    log_json: Annotated[
        bool, typer.Option("--log-json", help="JSON-lines progress events on stderr.")
    ] = False,
    as_json: JsonOpt = False,
) -> None:
    """Stages 2-4 against a story bundle."""
    from mnp_produce.project import Layout
    from mnp_produce.runner import ProductionRun, RunOptions

    try:
        cfg = _config(
            config,
            _flags(
                tts_provider=tts_provider,
                image_provider=image_provider,
                scenes_per_image=scenes_per_image,
                no_title_cards=no_title_cards,
                no_merge=no_merge,
                transitions=transitions,
                burn_subs=burn_subs or None,
                motion=motion or None,
                max_cost=max_cost,
            ),
            allow_non_16_9,
        )
        if keep_work:
            cfg.chapters.cleanup_scene_clips = False
        stages = _stages(only, skip)
        if resume and output is None:
            raise ConfigError("--resume needs --project (or -o): the project to continue")
    except MnpError as exc:
        _fail(exc, as_json=as_json)
        return
    root = Path(cfg.project.project_root)
    pre = run_preflight(
        story,
        cfg,
        stages=stages,
        project_dir=output or root,
        voice=voice_id,
        keep_work=keep_work,
    )
    project_dir = output
    if project_dir is None and pre.bundle is not None:
        project_dir = default_project_dir(
            root, pre.bundle.bundle_id, timestamp=not no_timestamp
        )
    payload = {
        "dry_run": dry_run,
        "project": str(project_dir) if project_dir else None,
        "stages": list(stages),
        "checks": [c.as_dict() for c in pre.checks],
        "estimate": pre.estimate.as_dict() if pre.estimate else None,
    }
    if as_json and (dry_run or pre.fatal):
        _print_json(payload)
    elif not as_json and not log_json:
        _show_checks(pre)
        if pre.estimate is not None:
            _show_estimate(pre.estimate)
        console.print(f"project {escape(str(project_dir))}")
        console.print(f"stages  {', '.join(stages) or 'none'}")
    try:
        pre.raise_first()
    except MnpError as exc:
        if not as_json:
            _fail(exc, as_json=False)
        raise typer.Exit(exit_code_for(exc)) from exc
    if dry_run:
        if not as_json:
            console.print("[bold]DRY RUN[/]  nothing was produced and nothing spent")
        return
    assert pre.bundle is not None and pre.estimate is not None and project_dir is not None
    paid = pre.estimate.total_usd > 0
    if paid and not yes:
        if not _interactive() or as_json or log_json:
            _fail(
                ConfigError(
                    f"this run is estimated at ${pre.estimate.total_usd:,.2f} and nobody is at "
                    "a terminal to confirm it: pass --yes"
                ),
                as_json=as_json,
            )
            return
        if not typer.confirm(f"Spend about ${pre.estimate.total_usd:,.2f}? Continue?"):
            raise typer.Exit(1)
    tools = pre.tools
    if tools is None:
        from mnp_produce.media.probe import find_tools

        tools = find_tools()
    production = ProductionRun(
        pre.bundle,
        cfg,
        Layout(project_dir),
        tools,
        RunOptions(
            stages=stages,
            chapters=chapters,
            scenes=scenes,
            resume=resume,
            force=force,
            voice=voice_id,
            allow_missing_refs=allow_missing_refs,
            review_characters=review_characters,
            loudnorm=not no_loudnorm,
        ),
        progress=_events(log_json),
    )
    try:
        summary = production.execute()
    except MnpError as exc:
        _fail(exc, as_json=as_json)
        return
    result = {
        "project": str(summary.project),
        "stopped_for_review": summary.stopped_for_review,
        "narrated": summary.narrated,
        "sheets": summary.sheets,
        "images": summary.images,
        "waiting_for_images": summary.waiting_for_images,
        "requests": str(summary.requests) if summary.requests else None,
        "motion_clips": summary.motion_clips,
        "rendered": summary.rendered,
        "failed_chapters": summary.failed_chapters,
        "published": summary.published,
        "final": str(summary.final) if summary.final else None,
        "warnings": summary.warnings,
        "spend": summary.spend,
    }
    if as_json:
        _print_json(result)
    elif not log_json:
        _show_summary(summary)
    if summary.failed_chapters:
        raise typer.Exit(7)


def _show_summary(summary) -> None:
    console.print()
    if summary.waiting_for_images:
        console.print(
            f"[bold]Waiting for {summary.waiting_for_images} image(s)[/]: make them as "
            f"{escape(str(summary.requests))} lists, save each in its folder under the name "
            "it gives, then run the production again with --resume."
        )
        return
    if summary.stopped_for_review:
        console.print(
            f"[bold]Stopped for review[/]: {summary.sheets} reference sheet(s) in "
            f"{escape(str(summary.project / '03_images' / '_characters'))}. Resume with "
            "--resume to draw the scenes."
        )
    else:
        console.print(f"[bold]Production[/]  {escape(str(summary.project))}")
        console.print(
            f"  narrated {summary.narrated} · sheets {summary.sheets} · "
            f"images {summary.images} · motion clips {summary.motion_clips} · "
            f"chapters rendered {len(summary.rendered)} · "
            f"published {summary.published}"
        )
        if summary.final:
            console.print(f"  [bold]{escape(str(summary.final))}[/]")
    console.print(f"  spent {_usd(float(summary.spend.get('total_usd', 0.0)))}")
    for warning in summary.warnings[:20]:
        console.print(f"  [yellow]warning[/] {escape(warning)}")
    if len(summary.warnings) > 20:
        console.print(f"  and {len(summary.warnings) - 20} more, in run.json")


LogJsonOpt = Annotated[
    bool, typer.Option("--log-json", help="JSON-lines progress events on stderr.")
]


class _Install:
    """An install's events: `run.start`, a `progress` record as it goes, a
    `heartbeat` after 60 s of silence (an unpack is minutes of it, NFR18),
    `run.finish` — or `run.error`, from `_fail`. Plain lines without
    `--log-json`."""

    HEARTBEAT_S = 60.0

    def __init__(self, command: str, log_json: bool, as_json: bool) -> None:
        import threading
        import time

        self.command = command
        self.as_json = as_json
        self.emit = self._attach() if log_json else None
        self._time = time.monotonic
        self.last = self._time()
        self.stage = "download"
        self.detail = ""
        self._stop = threading.Event()
        self._shown: dict[str, int] = {}
        self._beater = threading.Thread(target=self._beat, daemon=True)

    def __enter__(self) -> _Install:
        if self.emit is not None:
            self.emit("run.start", {"command": self.command, "version": __version__})
            self._beater.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._detach()

    def _attach(self):
        """JSON events on stderr, as `_events` sets them up, remembering what
        it changed so `_detach` puts the event logger back: run in a process
        that goes on (a test session), a handler left on a closed stream
        broke every later event stream."""
        import logging

        from mnp_core.infra.logs import EVENT_LOGGER, JsonFormatter, emit, enable_events
        from mnp_core.infra.redaction import RedactingFilter

        logger = logging.getLogger(EVENT_LOGGER)
        self._saved = (logger.level, logger.propagate)
        self._handler = logging.StreamHandler(sys.stderr)
        self._handler.setFormatter(JsonFormatter())
        self._handler.addFilter(RedactingFilter(_redactor()))
        logger.addHandler(self._handler)
        logger.propagate = False
        enable_events(True)

        def report(event: str, fields: dict) -> None:
            emit(event, **fields)

        return report

    def _detach(self) -> None:
        import logging

        from mnp_core.infra.logs import EVENT_LOGGER

        handler = getattr(self, "_handler", None)
        if handler is None:
            return
        logger = logging.getLogger(EVENT_LOGGER)
        logger.removeHandler(handler)
        logger.setLevel(self._saved[0])
        logger.propagate = self._saved[1]
        self._handler = None

    def _beat(self) -> None:
        while not self._stop.wait(5.0):
            if self._time() - self.last >= self.HEARTBEAT_S and self.emit is not None:
                self.last = self._time()
                self.emit("heartbeat", {"stage": self.stage, "detail": self.detail})

    def __call__(self, event: str, fields: dict) -> None:
        self.last = self._time()
        if event in ("stage", "progress"):
            self.stage = str(fields.get("stage", self.stage))
        if event == "progress":
            self.detail = str(fields.get("detail", ""))
        if self.emit is not None:
            self.emit(event, fields)
        elif not self.as_json and event == "progress":
            done, total = fields.get("done"), fields.get("in_scope")
            if isinstance(done, int) and isinstance(total, int) and total:
                step = done * 10 // total
                if self._shown.get(self.detail) != step:
                    self._shown[self.detail] = step
                    console.print(f"{escape(self.detail)}  {done:,} of {total:,} MB")
            else:
                console.print(escape(self.detail))

    def finish(self, fields: dict) -> None:
        self._stop.set()
        if self.emit is not None:
            self.emit("run.finish", {"command": self.command, **fields})


@app.command("kokoro-download")
def kokoro_download(
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
    log_json: LogJsonOpt = False,
) -> None:
    """Download Kokoro's model files (about 340 MB, once). Free."""
    from mnp_produce.providers.tts import kokoro

    with _Install("kokoro-download", log_json, as_json) as job:
        try:
            cfg = _config(config, {}, False)
            directory = kokoro.model_dir(cfg)
            job("stage", {"stage": "download", "status": "running"})

            def progress(name: str, done: int, total: int) -> None:
                job(
                    "progress",
                    {
                        "stage": "download",
                        "detail": name,
                        "done": done // 2**20,
                        "in_scope": max(1, total // 2**20),
                    },
                )

            written = kokoro.download(directory, progress=progress)
        except MnpError as exc:
            _fail(exc, as_json=as_json)
            return
        except Exception as exc:  # network failures arrive as httpx errors
            _fail(
                ConfigError(f"the Kokoro model could not be downloaded: {exc}"),
                as_json=as_json,
            )
            return
        job.finish({"model_dir": str(directory), "written": [str(p) for p in written]})
    if log_json and not as_json:
        return
    if as_json:
        _print_json({"model_dir": str(directory), "written": [str(p) for p in written]})
        return
    if written:
        console.print(f"Kokoro's model is in {escape(str(directory))}")
    else:
        console.print(f"Kokoro's model was already in {escape(str(directory))}")


@app.command("comfyui-install")
def comfyui_install(
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
    log_json: LogJsonOpt = False,
) -> None:
    """Install a ComfyUI of production's own (Windows, NVIDIA): ComfyUI, its
    IPAdapter nodes and an SD1.5 anime checkpoint, about 6.8 GB, once. Free.
    Running it again finishes an install that stopped."""
    from mnp_produce.providers.image import comfyui_setup as setup

    with _Install("comfyui-install", log_json, as_json) as job:
        try:
            cfg = _config(config, {}, False)
            found = setup.install(cfg, report=job)
        except MnpError as exc:
            _fail(exc, as_json=as_json)
            return
        except Exception as exc:  # network failures arrive as httpx errors
            _fail(ConfigError(f"ComfyUI could not be installed: {exc}"), as_json=as_json)
            return
        job.finish(found.as_dict())
    if as_json:
        _print_json(found.as_dict())
    elif not log_json:
        console.print(f"ComfyUI is installed in {escape(str(found.root))}")
        console.print("  checkpoints: " + escape(", ".join(found.checkpoints) or "none"))


@app.command("comfyui-status")
def comfyui_status(
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """What of the managed ComfyUI install is in place. Free; reads files only."""
    from mnp_produce.providers.image import comfyui_setup as setup

    try:
        cfg = _config(config, {}, False)
    except MnpError as exc:
        _fail(exc, as_json=as_json)
        return
    found = setup.status(cfg)
    if as_json:
        _print_json(found.as_dict())
        return
    if found.installed:
        console.print(f"installed in {escape(str(found.root))}")
    else:
        console.print(
            f"not installed in {escape(str(found.root))}: missing "
            f"{escape(', '.join(found.missing()))}"
        )
    console.print("checkpoints: " + escape(", ".join(found.checkpoints) or "none"))


@app.command()
def voices(
    tts_provider: TTSOpt = None,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """List the voices of the TTS provider. Kokoro's are local; ElevenLabs is asked."""
    from mnp_produce.media.probe import find_tools
    from mnp_produce.providers.tts.base import get_tts_provider

    try:
        cfg = _config(config, _flags(tts_provider=tts_provider), False)
        name = cfg.tts.provider
        if name == "kokoro":
            provider = get_tts_provider(name, config=cfg, tools=find_tools())
            found = provider.voices()
        else:
            from mnp_produce.providers.tts.elevenlabs import list_voices

            found = list_voices()
    except MnpError as exc:
        _fail(exc, as_json=as_json)
        return
    if as_json:
        _print_json({"provider": name, "voices": found})
        return
    if not found:
        console.print("no voices")
    for voice in found:
        console.print(escape(voice))


@app.command()
def providers(
    config: ConfigOpt = None,
    voice_id: VoiceOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Which TTS and image providers can be used now, and what each bills.
    Free; no network."""
    from mnp_produce.providers.readiness import (
        IMAGE_PROVIDERS,
        PLANNED_IMAGE_PROVIDERS,
        TTS_PROVIDERS,
        image_readiness,
        tts_readiness,
    )

    try:
        cfg = _config(config, {}, False)
    except MnpError as exc:
        _fail(exc, as_json=as_json)
        return
    tts = [tts_readiness(n, voice=voice_id, config=cfg).as_dict() for n in TTS_PROVIDERS]
    images = [
        {**image_readiness(n, config=cfg).as_dict(), "built": n in IMAGE_PROVIDERS}
        for n in (*IMAGE_PROVIDERS, *PLANNED_IMAGE_PROVIDERS)
    ]
    if as_json:
        _print_json(
            {
                "tts": {"active": cfg.tts.provider, "providers": tts},
                "image": {"active": cfg.image.provider, "providers": images},
            }
        )
        return
    for title, active, found in (
        ("TTS", cfg.tts.provider, tts),
        ("Images", cfg.image.provider, images),
    ):
        console.print(f"[bold]{title}[/]")
        for entry in found:
            mark = "[green]ready[/]" if entry["ready"] else "[yellow]not ready[/]"
            star = " (active)" if entry["name"] == active else ""
            console.print(f"  {escape(entry['name'])}{star}  {mark}  {escape(entry['detail'])}")


@app.command("config")
def show_config(
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Load the defaults and a --config file as a run would, and print the
    result: how to check a config file before using it. Free."""
    try:
        cfg = _config(config, {}, False)
    except MnpError as exc:
        _fail(exc, as_json=as_json)
        return
    if as_json:
        _print_json({"config": cfg.as_dict()})
        return
    from mnp_produce.config import resolved_yaml

    print(resolved_yaml(cfg), end="")


@app.command()
def version() -> None:
    """Print the version."""
    print(f"mnp-produce {__version__}")


def _entry() -> None:  # pragma: no cover - the console script calls `app`
    app()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(_entry())
