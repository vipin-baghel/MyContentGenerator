"""Archive, restore and delete whole story folders. PRD 12.5 "Library".

The archive is a hidden folder under the stories root, `.archive/`: the
Library never walks a hidden folder (`library.discover`) and no story URL
names one (`library.resolve_story_path`), so a story moved there leaves the
Library, every screen that spends money and every `mnp-story` command the
web runs, and keeps every file it had — bundles, checkpoint, edit copies — to
be put back by Restore exactly where it was. Being under the same root, the
move is one rename, never a copy.

`archive.json` in it records, for each archived folder, where it came from
and when (`ArchiveIndex`). It is a record of the archive's own, never a
story file: a folder in the archive with no entry is still listed, and
restored to the top of the stories root under its own name.

Every operation acts on a whole story folder, never part of one: a story's
`part_NN/` (or any folder inside a story, `enclosing_story`) is refused, as
is a folder reached through a link, or one that holds a link anywhere inside
(`links_inside`) — moving or deleting through one could reach outside the
root. Nothing is moved or deleted while a run this server supervises is on
the folder, or while any other writer holds the story's lock — a terminal
`mnp-story`, another server (`edits.exclusive`, the Edit screen's rule).

Deleting is two steps: the folder is first renamed into the archive's own
hidden trash (`.archive/.trash-<random>`), which takes it out of the Library
whole or not at all, and only then removed. On Windows a file another
program holds open stops a removal half way; the rename fails before
anything is gone instead, and a removal that stops after it leaves the rest
in the trash, said so, never a half-deleted story in the Library.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mnp_core.infra.files import write_text
from mnp_core.models.parts import enclosing_story

from mnp_web.commands import Roots
from mnp_web.library import (
    Library,
    StoryInfo,
    looks_like_story,
    resolve_story_path,
    windows_alias,
)

#: The archive, under the stories root. Hidden, so never a story.
ARCHIVE_DIR = ".archive"
#: Where each archived folder came from, inside the archive.
INDEX_FILE = "archive.json"
#: Prefix of a folder being deleted, inside the archive.
TRASH_PREFIX = ".trash-"

#: One archive change at a time in this server: two tabs archiving folders
#: of one name would otherwise pick the same free name.
_CHANGING = threading.Lock()


class Refused(Exception):
    """What was asked cannot be done, in words for the page; nothing changed
    (or, for a deletion, what is left and where)."""

    def __init__(self, message: str, *, status: int = 409) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class NotFound(Exception):
    """Not a story folder or an archived entry: the same answer for every
    such path, so a probe learns nothing about what exists where."""


# -- where things are ---------------------------------------------------------------


def archive_root(stories_root: Path) -> Path:
    return stories_root.resolve() / ARCHIVE_DIR


def _norm(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        return True


def links_inside(folder: Path) -> str | None:
    """The first link — symlink or junction — at or under `folder`, as a
    path relative to it (`.` for the folder), or None. Never followed."""
    if _is_link(folder):
        return "."
    for current, dirs, files in os.walk(folder, followlinks=False):
        here = Path(current)
        for name in sorted(dirs) + sorted(files):
            if _is_link(here / name):
                return (here / name).relative_to(folder).as_posix()
    return None


def story_folder(roots: Roots, rel: str) -> Path:
    """The story folder a URL names, for archiving or deleting it.

    `NotFound` for anything the Story screen would not show; `Refused` for a
    story this cannot act on whole: a part, or any folder inside another
    story, or one reached through a link."""
    path = resolve_story_path(roots, rel)
    if path is None or not looks_like_story(path):
        raise NotFound(rel)
    root = roots.stories_root.resolve()
    if _norm(root / rel) != _norm(path):
        raise Refused(
            f"{rel} is reached through a link, so it is not moved or deleted from here. "
            "Remove the link by hand."
        )
    around = enclosing_story(path, stop=root)
    if around is not None:
        outer = Path(around.folder).resolve()
        try:
            outer_rel = outer.relative_to(root).as_posix()
        except ValueError:
            outer_rel = path.parent.name
        raise Refused(
            f"{rel} is inside the story at {outer_rel}: only a whole story is archived or "
            f"deleted. Archive or delete {outer_rel} instead.",
            status=400,
        )
    return path


def _clean_name(name: str) -> bool:
    """A single folder name an archived entry may have."""
    return bool(
        name
        and "/" not in name
        and "\\" not in name
        and "\x00" not in name
        and not name.startswith(".")
        and not windows_alias(name)
    )


def entry_folder(stories_root: Path, name: str) -> Path:
    """The archived folder `name`, directly inside the archive and no link."""
    if not _clean_name(name):
        raise NotFound(name)
    aroot = archive_root(stories_root)
    path = aroot / name
    try:
        if _is_link(path) or not path.is_dir():
            raise NotFound(name)
        if path.resolve().parent != aroot.resolve():
            raise NotFound(name)
    except OSError as exc:
        raise NotFound(name) from exc
    return path


def _clean_rel(rel: object) -> str | None:
    """A recorded origin, if it is one a story may have come from: relative,
    `/`-separated, every segment a folder name the Library could list."""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or ":" in rel:
        return None
    parts = rel.split("/")
    if any(p in ("", ".", "..") or not _clean_name(p) for p in parts):
        return None
    return rel


# -- the archive's own record ---------------------------------------------------------


@dataclass(frozen=True)
class Recorded:
    #: Where under the stories root the folder was, as the Library wrote it.
    origin: str
    archived_at: datetime | None


def _read_index(aroot: Path) -> dict[str, dict]:
    try:
        data = json.loads((aroot / INDEX_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get("entries") if isinstance(data, dict) else None
    return {k: v for k, v in (entries or {}).items() if isinstance(v, dict)}


def _write_index(aroot: Path, entries: dict[str, dict]) -> None:
    document = {"version": 1, "entries": dict(sorted(entries.items()))}
    write_text(aroot / INDEX_FILE, json.dumps(document, indent=2, ensure_ascii=False) + "\n")


def _recorded(entries: dict[str, dict], name: str) -> Recorded:
    raw = entries.get(name) or {}
    origin = _clean_rel(raw.get("from")) or name
    when = None
    with contextlib.suppress(KeyError, ValueError):
        when = datetime.fromisoformat(str(raw["archived_at"]))
    return Recorded(origin=origin, archived_at=when)


# -- what the archive holds -----------------------------------------------------------


@dataclass
class Archived:
    name: str
    path: Path
    recorded: Recorded
    #: The story as the Library reads it, or None for a folder that does not
    #: look like one.
    story: StoryInfo | None
    #: Whether a folder of the origin's name is in the Library now, so Restore
    #: would be refused.
    origin_taken: bool


def archived(stories_root: Path, catalogue: Library) -> list[Archived]:
    """Every folder in the archive, newest archived first. `catalogue` reads
    the archive (a `Library` rooted at it), so nothing outside is opened."""
    aroot = archive_root(stories_root)
    root = stories_root.resolve()
    entries = _read_index(aroot)
    found: list[Archived] = []
    try:
        children = sorted(aroot.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for child in children:
        if not _clean_name(child.name) or _is_link(child) or not child.is_dir():
            continue
        recorded = _recorded(entries, child.name)
        story = catalogue.story(child) if looks_like_story(child) else None
        found.append(
            Archived(
                name=child.name,
                path=child,
                recorded=recorded,
                story=story,
                origin_taken=os.path.lexists(root / recorded.origin),
            )
        )
    found.sort(
        key=lambda a: (
            a.recorded.archived_at is None,
            -(a.recorded.archived_at.timestamp()) if a.recorded.archived_at else 0,
            a.name.lower(),
        )
    )
    return found


def leftover_trash(stories_root: Path) -> list[str]:
    """Deletions that stopped half way: what remains, by folder name."""
    try:
        return sorted(
            p.name
            for p in archive_root(stories_root).iterdir()
            if p.name.startswith(TRASH_PREFIX)
        )
    except OSError:
        return []


@dataclass(frozen=True)
class Contents:
    files: int
    bytes: int

    @property
    def size(self) -> str:
        n = float(self.bytes)
        for unit in ("bytes", "KB", "MB", "GB"):
            if n < 1024 or unit == "GB":
                return f"{int(n)} bytes" if unit == "bytes" else f"{n:.1f} {unit}"
            n /= 1024
        return f"{self.bytes} bytes"  # pragma: no cover


def contents(folder: Path) -> Contents:
    """How many files the folder holds and their size, links not followed."""
    files = size = 0
    for current, _dirs, names in os.walk(folder, followlinks=False):
        for name in names:
            files += 1
            with contextlib.suppress(OSError):
                size += (Path(current) / name).lstat().st_size
    return Contents(files=files, bytes=size)


# -- changes --------------------------------------------------------------------------


def _free_name(aroot: Path, wanted: str) -> str:
    base = wanted if _clean_name(wanted) else "story"
    name, n = base, 2
    while os.path.lexists(aroot / name):
        name, n = f"{base}-{n}", n + 1
    return name


def _move(source: Path, target: Path, *, what: str) -> None:
    try:
        os.rename(source, target)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise Refused(
            f"{what} could not be moved ({reason}): nothing was changed. A file in it may "
            "be open in another program; close it and try again."
        ) from exc


def archive_story(roots: Roots, supervisor, rel: str) -> str:
    """Move the story at `rel` into the archive; its name there."""
    from mnp_web.edits import LockedElsewhere, exclusive
    from mnp_web.runs import Conflict

    folder = story_folder(roots, rel)
    root = roots.stories_root.resolve()
    linked = links_inside(folder)
    if linked is not None:
        raise Refused(
            f"{rel} holds a link ({linked}), which is not moved from here: a link inside "
            "the archive could still lead outside it. Remove the link by hand first."
        )
    try:
        with exclusive(supervisor, folder, "the story is being archived"), _CHANGING:
            aroot = archive_root(root)
            aroot.mkdir(exist_ok=True)
            name = _free_name(aroot, folder.name)
            _move(folder, aroot / name, what=rel)
            entries = _read_index(aroot)
            entries[name] = {
                "from": folder.relative_to(root).as_posix(),
                "archived_at": datetime.now(UTC).isoformat(timespec="seconds"),
            }
            # Unrecorded, it is archived all the same: Restore then puts it at
            # the top of the stories root under its own name.
            with contextlib.suppress(OSError):
                _write_index(aroot, entries)
    except Conflict as exc:
        raise Refused(
            f"Run {exc.job.run_id} is {exc.job.status} on this story, so it was not "
            "archived. Stop the run, or wait for it to finish."
        ) from exc
    except LockedElsewhere as exc:
        raise Refused(exc.message.replace("nothing was saved", "it was not archived")) from exc
    return name


def restore(roots: Roots, supervisor, name: str) -> str:
    """Put the archived folder `name` back where it came from; that path."""
    from mnp_web.runs import Conflict

    root = roots.stories_root.resolve()
    folder = entry_folder(root, name)
    aroot = archive_root(root)
    with _CHANGING:
        origin = _recorded(_read_index(aroot), name).origin
        target = root / origin
        if os.path.lexists(target):
            raise Refused(
                f"A folder {origin} is in the stories root again, so {name} was not "
                "restored over it. Move or rename that folder, then restore."
            )
        if enclosing_story(target, stop=root) is not None:
            raise Refused(
                f"{origin} now lies inside another story, so {name} was not restored "
                "there: a story inside a story is one the Library never finds."
            )
        workspace = roots.workspace.resolve()
        if target.resolve() == workspace or target.resolve().is_relative_to(workspace):
            raise Refused(f"{origin} is inside the mnp-web workspace; not restored there.")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise Refused(
                f"The folder for {origin} could not be made ({exc.strerror}); nothing was "
                "changed."
            ) from exc
        if not target.parent.resolve().is_relative_to(root):
            raise Refused(f"{origin} leads outside the stories root; not restored there.")
        try:
            with supervisor.hold(target, "the story is being restored"):
                _move(folder, target, what=name)
        except Conflict as exc:
            raise Refused(
                f"Run {exc.job.run_id} is {exc.job.status} on {origin}, so {name} was not "
                "restored there."
            ) from exc
        entries = _read_index(aroot)
        if entries.pop(name, None) is not None:
            with contextlib.suppress(OSError):
                _write_index(aroot, entries)
    return origin


def _remove(folder: Path, aroot: Path, *, what: str) -> None:
    """Take `folder` out whole (a rename into the trash), then remove it."""
    aroot.mkdir(exist_ok=True)
    trash = aroot / f"{TRASH_PREFIX}{secrets.token_hex(6)}"
    _move(folder, trash, what=what)
    errors: list[str] = []

    def failed(_function, path, exc) -> None:
        errors.append(str(path))

    shutil.rmtree(trash, onexc=failed)
    if os.path.lexists(trash):
        raise Refused(
            f"{what} is out of the Library, but {len(errors) or 'some'} of its files could "
            f"not be removed and are left in {ARCHIVE_DIR}/{trash.name} under the stories "
            "root — a file there may be open in another program. Delete that folder by "
            "hand.",
            status=500,
        )


def delete_story(roots: Roots, supervisor, rel: str) -> None:
    """Delete the story at `rel`, every file of it."""
    from mnp_web.edits import LockedElsewhere, exclusive
    from mnp_web.runs import Conflict

    folder = story_folder(roots, rel)
    linked = links_inside(folder)
    if linked is not None:
        raise Refused(
            f"{rel} holds a link ({linked}), which is not deleted from here: removing "
            "through one could reach outside the stories root. Remove the link by hand."
        )
    try:
        with exclusive(supervisor, folder, "the story is being deleted"), _CHANGING:
            _remove(folder, archive_root(roots.stories_root), what=rel)
    except Conflict as exc:
        raise Refused(
            f"Run {exc.job.run_id} is {exc.job.status} on this story, so nothing was "
            "deleted. Stop the run, or wait for it to finish."
        ) from exc
    except LockedElsewhere as exc:
        raise Refused(exc.message.replace("nothing was saved", "nothing was deleted")) from exc


def delete_archived(stories_root: Path, name: str) -> None:
    """Delete the archived folder `name`, every file of it."""
    root = stories_root.resolve()
    folder = entry_folder(root, name)
    linked = links_inside(folder)
    if linked is not None:
        raise Refused(
            f"{name} holds a link ({linked}), which is not deleted from here. Remove the "
            "link by hand."
        )
    aroot = archive_root(root)
    with _CHANGING:
        _remove(folder, aroot, what=name)
        entries = _read_index(aroot)
        if entries.pop(name, None) is not None:
            with contextlib.suppress(OSError):
                _write_index(aroot, entries)


__all__ = [
    "ARCHIVE_DIR",
    "INDEX_FILE",
    "Archived",
    "Contents",
    "NotFound",
    "Refused",
    "archive_root",
    "archive_story",
    "archived",
    "contents",
    "delete_archived",
    "delete_story",
    "entry_folder",
    "leftover_trash",
    "links_inside",
    "restore",
    "story_folder",
]
