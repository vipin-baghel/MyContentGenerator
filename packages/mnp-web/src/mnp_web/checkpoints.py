"""What a folder's checkpoint says, asked of mnp-story. PRD 12.5, 12.7.

`.work/story_state.json` is the story side's internal, versioned resume
state, and this module never parses it. What the screens say about it —
whose it is (an outline's, or a prose run's), what it holds, whether a run
here stopped before it finished, what `generate --resume` would buy next and
with which settings — is `mnp-story show <folder> --what checkpoint --json`,
the story side's own reading of it (`mnp_story.checkpoint_view`).

The screens used to guess all of that from file times: a checkpoint newer
than `story.json` was a run that stopped, one no newer than the outline's
files was the outline's own. A copy that does not keep times (`cp -r`, a
zip, some sync tools) made every guess wrong at once, and nothing on a page
said so. Now nothing is decided from a file's time.

Asked through `StoryCLI.cached`, keyed on the checkpoint's and every
bundle's size and mtime — which only says when to ask again, never what the
answer is — so a Library of forty stories starts no process on a second
view, and the first asks them in parallel (`read_views`). With mnp-story not
installed (NFR20) no process is started. When it is installed but cannot
answer, the failure is not cached (`StoryCLI.cached` keeps only answers), so
the next view asks again. Either way the view says why it could not be read
(`CheckpointView.unavailable`): the screens then offer no continuation, and
say the checkpoint could not be read, rather than guess.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from mnp_web.commands import RequestError, Roots, build_free
from mnp_web.storycli import StoryCLI, StoryCLIError

#: The resume checkpoint `mnp-story` keeps. This module only says whether
#: it is there; what it holds is the CLI's to read.
CHECKPOINT = Path(".work") / "story_state.json"

#: `StoryInfo.continuation`, as `show --what checkpoint` names it: continue
#: a run that stopped before it finished;
RESUME = "resume"
#: buy the prose of an outline, from the checkpoint `outline` writes;
PROSE = "prose"
#: buy the next part (or the rest) of a story bought with `--through-part`.
NEXT_PART = "part"
CONTINUATIONS = (RESUME, PROSE, NEXT_PART)

#: How many `show` processes the Library starts at once on a first view.
MAX_WORKERS = 8


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass(frozen=True)
class CheckpointView:
    """`show --what checkpoint --json`'s `checkpoint`, or why there is none.

    Every property reads the CLI's answer and nothing else; one that does
    not apply is None or empty. `known` is whether anything may be said from
    it: the CLI answered and read the checkpoint.
    """

    #: The CLI's `checkpoint` object as it answered — every key present — or
    #: empty when it could not be asked.
    data: dict = field(default_factory=dict)
    #: Why mnp-story could not be asked, in words; "" when it answered.
    unavailable: str = ""

    # -- whether it was read ------------------------------------------------

    @property
    def answered(self) -> bool:
        return not self.unavailable

    @property
    def exists(self) -> bool:
        return self.answered and self.data.get("exists") is True

    @property
    def known(self) -> bool:
        """The checkpoint was there and the CLI read it."""
        return self.exists and self.data.get("readable") is True

    @property
    def problem(self) -> str:
        """What the CLI said is wrong with it: unreadable, from an earlier
        build that did not record its run's settings, …"""
        return str(self.data.get("problem") or "") if self.answered else ""

    @property
    def why_unread(self) -> str:
        """Why nothing is said from it, in words; "" when it was read."""
        if self.unavailable:
            return self.unavailable
        if not self.exists:
            return "there is no checkpoint here"
        if not self.known:
            return f"mnp-story could not read it: {self.problem or 'no reason given'}"
        return ""

    # -- whose it is and what it holds --------------------------------------

    @property
    def kind(self) -> str | None:
        """`outline`, `prose` or `unknown` (a checkpoint older than the
        record of what its run was agreed for)."""
        return str(self.data.get("kind")) if self.known and self.data.get("kind") else None

    @property
    def agreed(self) -> dict:
        return _dict(self.data.get("agreed")) if self.known else {}

    @property
    def holds(self) -> dict:
        return _dict(self.data.get("holds")) if self.known else {}

    @property
    def title(self) -> str:
        """The blueprint's title, as the checkpoint holds it: the run's own."""
        title = self.holds.get("title")
        return title if isinstance(title, str) else ""

    @property
    def chapters_written(self) -> list[str]:
        return [str(c) for c in self.holds.get("chapters_written") or []]

    @property
    def whose(self) -> str:
        """`an outline's`, `a prose run's` or `a run's`, for a sentence."""
        return {"outline": "an outline's", "prose": "a prose run's"}.get(
            self.kind or "", "a run's"
        )

    @property
    def holds_words(self) -> str:
        """What it holds, in words: "the blueprint, the arc outline, 12
        chapter plans and 3 of 10 chapters written"."""
        holds = self.holds
        items = []
        if holds.get("blueprint"):
            items.append("the blueprint")
        if holds.get("outline"):
            items.append("the arc outline")
        plans = _int(holds.get("chapter_plans")) or 0
        if plans:
            items.append(f"{plans} chapter plan{'' if plans == 1 else 's'}")
        written = len(self.chapters_written)
        total = _int(holds.get("story_chapters")) or 0
        if written:
            of = f" of {total}" if total and total != written else ""
            items.append(
                f"{written}{of} chapter{'' if (total or written) == 1 else 's'} written"
            )
        if not items:
            return "nothing yet"
        return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]

    @property
    def spend(self) -> dict:
        return _dict(self.data.get("spend")) if self.known else {}

    @property
    def updated_at(self) -> datetime | None:
        """When its run last saved it, as the checkpoint itself records —
        which a copy carries, unlike the file's own time."""
        raw = self.data.get("updated_at") if self.known else None
        if not isinstance(raw, str) or not raw:
            return None
        try:
            when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        return when if when.tzinfo else when.replace(tzinfo=UTC)

    @property
    def parts(self) -> list[dict]:
        return (
            [p for p in self.data.get("parts") or [] if isinstance(p, dict)]
            if self.known
            else []
        )

    @property
    def folder(self) -> dict:
        return _dict(self.data.get("folder")) if self.known else {}

    def outline_file(self, name: str) -> str | None:
        """`matches`, `differs`, `absent` or `unreadable`: `story_bible.json`
        or `outline.json` beside it against what the checkpoint holds."""
        found = _dict(self.folder.get("outline_files")).get(name)
        return str(found) if found else None

    @property
    def writes_outline_prose(self) -> bool:
        """A prose run's checkpoint whose blueprint is the one beside it: a
        `generate --resume` continuing the outline written here."""
        return self.kind == PROSE and self.outline_file("story_bible.json") == "matches"

    # -- what continuing it takes -------------------------------------------

    @property
    def continuation(self) -> str | None:
        """What `generate --resume` does here: `resume`, `prose`, `part`, or
        None when there is nothing to do."""
        found = self.data.get("continuation") if self.known else None
        return found if found in CONTINUATIONS else None

    @property
    def resume(self) -> dict:
        return _dict(self.data.get("resume")) if self.known else {}

    @property
    def as_agreed(self) -> dict:
        """What a resume within its run's agreement buys (none for an
        outline's checkpoint, whose agreement covers no prose)."""
        return _dict(self.resume.get("as_agreed"))

    @property
    def next_step(self) -> dict:
        """The step beyond the agreement: the prose, the next part."""
        return _dict(self.resume.get("next"))

    @property
    def next_part(self) -> int | None:
        """The part `generate --resume --through-part N` buys next."""
        if self.continuation != NEXT_PART:
            return None
        return _int(self.next_step.get("through_part"))

    @property
    def resume_scope(self) -> int | None:
        """The last part a resume within the agreement buys, or None for
        every part."""
        return _int(self.as_agreed.get("through_part"))

    @property
    def step(self) -> dict:
        """The `resume` entry the continuation is: what it buys and asks."""
        if self.continuation == RESUME:
            return self.as_agreed
        if self.continuation in (PROSE, NEXT_PART):
            return self.next_step
        return {}

    @property
    def chapters_left(self) -> int | None:
        """How many chapters the continuation writes, as the CLI counts
        them (`work_left.chapter`)."""
        return _int(_dict(self.step.get("work_left")).get("chapter"))

    @property
    def resume_flags(self) -> dict:
        """The `generate` options a resume must be given, named as `schema
        --json` names them: exactly what the run's identity records."""
        return _dict(self.data.get("resume_flags")) if self.known else {}


def watched(folder: Path) -> list[Path]:
    """The files whose change can change the answer: the checkpoint, the
    story's own files, and each part's bundle — the view compares the
    bundles with the checkpoint's chapters."""
    names = ("bundle.json", "script.json", "story.json", "story_bible.json", "outline.json")
    out = [folder / CHECKPOINT, *(folder / n for n in names)]
    try:
        subfolders = sorted(
            p for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".")
        )
    except OSError:
        subfolders = []
    for sub in subfolders:
        out += [sub / "bundle.json", sub / "script.json"]
    return out


def read_view(cli: StoryCLI, roots: Roots, folder: Path, *, tidy=None) -> CheckpointView:
    """The checkpoint view of `folder`: one free `show` process, or none
    when the answer is cached or mnp-story is not installed. Never raises.

    `tidy` shortens a refusal for a page (the stories root's own path off it).
    """
    if not cli.installed:
        return CheckpointView(
            unavailable=(
                "mnp-story is not installed beside this server, so the checkpoint could "
                "not be read"
            )
        )
    try:
        built = build_free(
            cli.schema(),
            "show",
            {"bundle": str(folder), "what": "checkpoint"},
            roots=roots,
            managed={"as_json": True},
        )
        payload = cli.cached(built.args, watch=watched(folder))
    except StoryCLIError as exc:
        if exc.error == "ProgramMissing":
            return CheckpointView(
                unavailable=(
                    "mnp-story is not installed beside this server, so the checkpoint "
                    "could not be read"
                )
            )
        detail = tidy(exc.detail) if tidy is not None else exc.detail
        return CheckpointView(
            unavailable=f"mnp-story could not describe it ({exc.error}: {detail})"
        )
    except RequestError as exc:
        # An mnp-story whose `show` has no checkpoint view, or a folder this
        # server will not name to it.
        return CheckpointView(
            unavailable=(
                f"this mnp-story cannot describe a checkpoint ({exc.error}); an older one "
                "has no `show --what checkpoint`: upgrade it"
            )
        )
    view = payload.get("checkpoint")
    if not isinstance(view, dict):
        return CheckpointView(
            unavailable=(
                "mnp-story's answer has no checkpoint view; it may be newer than mnp-web"
            )
        )
    return CheckpointView(data=view)


def read_views(
    cli: StoryCLI, roots: Roots, folders: Iterable[Path], *, tidy=None
) -> dict[Path, CheckpointView]:
    """`read_view` for each folder, in parallel: the Library's first view of
    a root with many stories asks them all at once."""
    wanted = list(dict.fromkeys(folders))
    if not wanted:
        return {}
    if len(wanted) == 1 or not cli.installed:
        return {f: read_view(cli, roots, f, tidy=tidy) for f in wanted}
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(wanted))) as pool:
        futures = {f: pool.submit(read_view, cli, roots, f, tidy=tidy) for f in wanted}
        return {f: future.result() for f, future in futures.items()}


def _state_tools(state) -> tuple[StoryCLI, Roots, object]:
    from mnp_web.library import tidy

    settings = state.settings
    roots = Roots(settings.stories_root, settings.workspace)

    def shorten(text: str) -> str:
        return tidy(state.redactor.redact(text), settings.stories_root)

    return state.story_cli, roots, shorten


def for_folder(state, folder: Path) -> CheckpointView:
    """`read_view` with the app's CLI, roots and redactor (`app.state`)."""
    cli, roots, shorten = _state_tools(state)
    return read_view(cli, roots, folder, tidy=shorten)


def label(state, story):
    """`story` with its checkpoint read (`library.labelled`), or as it is
    when it has none to read."""
    from mnp_web.library import labelled

    if not story.asks_checkpoint:
        return story
    return _labelled(labelled, story, for_folder(state, story.path))


def label_all(state, stories: Sequence) -> list:
    """`label` for every story, their checkpoints read in parallel."""
    from mnp_web.library import labelled

    cli, roots, shorten = _state_tools(state)
    asking = [s.path for s in stories if s.asks_checkpoint]
    views = read_views(cli, roots, asking, tidy=shorten)
    return [_labelled(labelled, s, views[s.path]) if s.path in views else s for s in stories]


def _labelled(labelled, story, view: CheckpointView):
    """`labelled`, never failing a page that lists every story: a view it
    cannot apply is a checkpoint that could not be read."""
    try:
        return labelled(story, view)
    except Exception as exc:  # the Library lists every story, whatever this one is
        return labelled(
            story,
            CheckpointView(unavailable=f"its view could not be applied ({type(exc).__name__})"),
        )


__all__ = [
    "CHECKPOINT",
    "CONTINUATIONS",
    "NEXT_PART",
    "PROSE",
    "RESUME",
    "CheckpointView",
    "for_folder",
    "label",
    "label_all",
    "read_view",
    "read_views",
    "watched",
]
