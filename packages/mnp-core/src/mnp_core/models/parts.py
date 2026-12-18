"""Which bundles in a folder are the parts of one story, and what a story folder is.

PRD 3.4: a part is a bundle whose `bundle.json` says so — `part.story_id`,
`part.number` and `part.of` — and never a folder whose name starts with
`part_`. Windows Explorer's "part_01 - Copy", a `backup_part_01`, a single
video someone parked inside the story folder: each used to be taken for a
part. `validate --renumber` renumbered three "parts" of a two-part story, and
the backup's scene-id map overwrote the real part's, so part one came out
numbered from 0242; and a backup that sorted first stood in for part one in
the closure check.

So the story's parts are read from the manifests, here, for both halves'
readers: `mnp-story validate` and `show`, and the web module's Library, which
must agree with them about which bundles a story has. Two bundles claiming
the same part of the same story are a conflict to refuse, not a choice to
make: which one is the real part is not something a program can know. A
bundle of another story, or a single video, is left alone and said so.

Imports nothing but `mnp_core`, like the rest of this package.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from mnp_core.infra.errors import BundleError
from mnp_core.models.bundle import STORY_INDEX, BundleManifest, StoryIndex, describe_error

#: What `generate` checkpoints into, beside a story.
CHECKPOINT = Path(".work") / "story_state.json"

#: Files whose presence makes a folder a story, and what each says it is: a
#: bundle (or a part of a story in parts), a story in parts, an outline.
STORY_MARKERS = (
    ("bundle.json", "a bundle"),
    ("script.json", "a bundle"),
    (STORY_INDEX, "a story in parts"),
    ("story_bible.json", "an outline"),
    ("outline.json", "an outline"),
)


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@dataclass(frozen=True)
class Ignored:
    """A bundle folder beside the parts that is not one of them, and why."""

    folder: Path
    reason: str

    @property
    def note(self) -> str:
        return (
            f"{self.folder.name}/ is not a part of this story, so it is left alone: "
            f"{self.reason}"
        )


@dataclass
class StoryParts:
    """The parts of one story found in a folder, by their manifests."""

    root: Path
    #: The story they belong to: `story.json`'s, or the one id the manifests
    #: here share. Empty when there is none.
    story_id: str = ""
    #: How many parts the manifests say the story has; 0 when none was read.
    of: int = 0
    #: Part number -> its folder. Where `conflicts` names a number, the first
    #: of the folders claiming it, so a reader that only reports has one to show.
    parts: dict[int, Path] = field(default_factory=dict)
    #: Bundle folders here that are not parts of this story.
    ignored: list[Ignored] = field(default_factory=list)
    #: Parts `story.json` lists as written that no bundle here claims.
    missing: list[int] = field(default_factory=list)
    #: Why these parts cannot be trusted as one story: a part claimed twice,
    #: parts of several stories with nothing to say which, manifests that
    #: disagree on the part count. Each a sentence.
    conflicts: list[str] = field(default_factory=list)

    @property
    def folders(self) -> list[Path]:
        """Each part's folder, in part order."""
        return [self.parts[n] for n in sorted(self.parts)]

    @property
    def notes(self) -> list[str]:
        """What was found and left out, for a person: every ignored folder,
        and every written part with no bundle here."""
        out = [i.note for i in self.ignored]
        out += [
            f"part {n} is listed in {STORY_INDEX} as written, but no bundle here claims it"
            for n in self.missing
        ]
        return out

    def check(self) -> None:
        """Raise `BundleError` naming every conflict, if there is one."""
        if self.conflicts:
            raise BundleError(f"{self.root}: " + "; ".join(self.conflicts))


def find_parts(
    root: Path,
    *,
    story_id: str | None = None,
    read_text: Callable[[Path], str] = _read_text,
    skip: Callable[[Path], bool] | None = None,
) -> StoryParts:
    """The parts of the story in `root`, from the manifests of its subfolders.

    `story_id` names the story when the caller knows it (a part looking for
    its siblings); otherwise it is `story.json`'s, else the one story id the
    manifests here share. A subfolder whose `bundle.json` will not read is a
    part only when `story.json` names it as one's folder — loading it then
    says what is wrong with it — and is otherwise ignored, with the reason.

    `read_text` reads a file (the web module passes one that refuses a link
    out of its stories root); `skip` leaves a subfolder unread altogether.
    Never raises for what it finds: see `StoryParts.check`.
    """
    root = Path(root)
    found = StoryParts(root=root)
    index: StoryIndex | None = None
    if story_id is None:
        try:
            index = StoryIndex.model_validate_json(read_text(root / STORY_INDEX))
        except (OSError, ValueError):  # absent or unreadable: decided from the parts
            index = None
    # `story.json` names each written part's folder. Only ever compared with
    # a folder found on disk, never opened as a path.
    listed = {p.bundle: p.number for p in index.parts if p.bundle} if index else {}

    claims: dict[int, list[Path]] = {}
    manifests: list[tuple[Path, BundleManifest]] = []
    try:
        children = sorted(
            (p for p in root.iterdir() if not p.name.startswith(".")),
            key=lambda p: p.name,
        )
    except OSError:
        children = []
    for child in children:
        try:
            if not child.is_dir() or (skip is not None and skip(child)):
                continue
            holds = (child / "bundle.json").is_file() or (child / "script.json").is_file()
        except OSError:
            continue
        if not holds:
            continue
        try:
            manifest = BundleManifest.model_validate_json(read_text(child / "bundle.json"))
        except FileNotFoundError:
            reason = "it holds no bundle.json"
        except OSError as exc:
            reason = f"its bundle.json cannot be read ({exc})"
        except ValueError as exc:
            reason = f"its bundle.json is not a manifest ({describe_error(exc)})"
        else:
            manifests.append((child, manifest))
            continue
        if child.name in listed:
            claims.setdefault(listed[child.name], []).append(child)
        else:
            found.ignored.append(
                Ignored(child, f"{reason}, so which story it belongs to cannot be told")
            )

    wanted = story_id if story_id is not None else (index.story_id if index else None)
    if wanted is None:
        stories: dict[str, list[str]] = {}
        for child, manifest in manifests:
            if manifest.part.of > 1 and manifest.part.story_id:
                stories.setdefault(manifest.part.story_id, []).append(f"{child.name}/")
        if len(stories) > 1:
            found.conflicts.append(
                "it holds parts of more than one story ("
                + "; ".join(
                    f"{sid}: {', '.join(names)}" for sid, names in sorted(stories.items())
                )
                + f") and no {STORY_INDEX} to say which is this one's; keep one story "
                "per folder"
            )
            wanted = ""
        else:
            wanted = next(iter(stories), "")
    found.story_id = wanted

    counts: dict[int, list[str]] = {}
    for child, manifest in manifests:
        part = manifest.part
        if part.of <= 1:
            found.ignored.append(
                Ignored(child, "it is a single-video bundle, not a part of a story in parts")
            )
        elif not wanted or part.story_id != wanted:
            if found.conflicts and not wanted:
                continue  # already named, story by story
            found.ignored.append(
                Ignored(
                    child,
                    f"it is part {part.number} of another story "
                    f"({part.story_id or 'with no story id'}), not of {wanted or 'this one'}",
                )
            )
        else:
            claims.setdefault(part.number, []).append(child)
            counts.setdefault(part.of, []).append(f"{child.name}/")
            if part.number > part.of:
                found.conflicts.append(
                    f"{child.name}/ claims to be part {part.number} of {part.of}"
                )
    if len(counts) > 1:
        found.conflicts.append(
            "its parts disagree on how many parts the story has ("
            + "; ".join(f"{', '.join(names)} say {n}" for n, names in sorted(counts.items()))
            + ")"
        )
    found.of = max(counts) if counts else (len(index.parts) if index else 0)

    for number, folders in sorted(claims.items()):
        if len(folders) > 1:
            names = ", ".join(f"{f.name}/" for f in folders)
            found.conflicts.append(
                f"part {number} of {wanted or 'this story'} is claimed by more than one "
                f"folder ({names}) — a copy of a part left inside the story folder, most "
                "likely. Which is the real part is not something to guess: move the copy "
                "out, so there is one bundle per part"
            )
        found.parts[number] = folders[0]
    if index is not None:
        found.missing = [
            p.number for p in index.parts if p.status == "written" and p.number not in claims
        ]
    return found


@dataclass(frozen=True)
class Enclosing:
    """A story folder above a path, and what makes it one."""

    folder: Path
    #: "a bundle", "a story in parts", "an outline", "a run's checkpoint".
    what: str
    #: The file that says so, relative to `folder`.
    marker: str


def story_marker(folder: Path) -> Enclosing | None:
    """What makes `folder` a story — a bundle, a story in parts, an outline, a
    run's checkpoint — or None when nothing does."""
    folder = Path(folder)
    try:
        for name, what in STORY_MARKERS:
            if (folder / name).is_file():
                return Enclosing(folder, what, name)
        if (folder / CHECKPOINT).is_file():
            return Enclosing(folder, "a run's checkpoint", CHECKPOINT.as_posix())
    except OSError:
        return None
    return None


def enclosing_story(path: Path, *, stop: Path | None = None) -> Enclosing | None:
    """The nearest folder above `path` that is a story, or None.

    A story written inside another is one nobody finds again: the Library
    never walks a story's inside, a part folder gains a phantom bundle, and
    `validate` of the outer story reads the inner one as a part or a stray.
    `stop` bounds the walk (the web's stories root, itself not checked);
    otherwise it goes to the top of the filesystem.
    """
    path = Path(path).resolve()
    stop = Path(stop).resolve() if stop is not None else None
    for ancestor in path.parents:
        if stop is not None and (ancestor == stop or not ancestor.is_relative_to(stop)):
            break
        found = story_marker(ancestor)
        if found is not None:
            return found
    return None


__all__ = [
    "CHECKPOINT",
    "STORY_MARKERS",
    "Enclosing",
    "Ignored",
    "StoryParts",
    "enclosing_story",
    "find_parts",
    "story_marker",
]
