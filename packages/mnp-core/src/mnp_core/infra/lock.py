"""One writer per story folder: an OS lock in the story's root.

A story folder has writers in three places: `mnp-story` in a terminal
(`generate`, `outline`, `regen-chapter`, `validate`), a run `mnp-web` started,
and the web's Edit screen. `mnp-web` only ever saw its own jobs, so a
terminal `generate --resume` and a run the browser started on the same folder
each wrote `.work/story_state.json` over the other's — paid chapters lost —
each held its own `--max-cost` against the same prior spend, and the spend
recorded was whichever saved last.

So every writer takes this lock, non-blocking, before it reads what it is
about to replace, and holds it until it ends. It is an OS lock
(`msvcrt.locking` on Windows, `fcntl.flock` elsewhere), not a pid file:
the operating system releases it when the process dies, however it dies, so
a crashed run never strands its story.

* **Where.** `<root>/.work/writer.lock`, where `root` is the folder that holds
  (or will hold) the story's checkpoint: the folder itself, or for one part of
  a story in parts — by its manifest, never its folder name — the story's
  root (`lock_root`). Validating `part_02` and resuming the story it belongs
  to are two writers of one story.
* **Who holds it.** The holder writes its pid, the command and when it took
  the lock into the file — never an argument's value — so a refusal and
  `show --what checkpoint` can say who. On Windows the lock is a byte far past
  the end of the file, so those facts stay readable to others; `flock` locks
  nothing a reader needs.
* **Gone when let go.** A release removes the file — and a `.work/`, or a new
  run's folder, that taking it created and nothing else filled — so a
  validated bundle or a declined prompt leaves no trace. That is safe because
  a writer that took the lock checks it still holds the file at the path
  (`_still_there`): one that opened the file a moment before it was removed
  opens the new one instead. A process that dies leaves the file, unlocked
  and harmless.
* **Re-entrant in one thread.** A command that takes it and then calls code
  that takes it again (the same story) is not refused; another thread of the
  same process is, since it would be a second writer.
* **Never written through a link.** The lock file is opened, not replaced
  (`files.write_text` cannot hold a lock), so the open itself is guarded: no
  `.work` that resolves outside the root, no lock file that is a link, a
  directory or a file with a second hard link, `O_NOFOLLOW` where there is one.
* **A probe never writes.** `probe` opens an existing lock file read-only and
  tries the lock for an instant; with no file there is no holder, and nothing
  is created. A writer arriving in that instant retries briefly
  (`ACQUIRE_ATTEMPTS`) rather than being refused by a reader.

Imports nothing but the standard library and `mnp_core`.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mnp_core.infra.errors import ConfigError, MnpError

#: The lock file, relative to the story root.
LOCK_FILE = Path(".work") / "writer.lock"

#: Where the Windows byte-range lock sits: far past any holder record, so the
#: record itself is never inside the locked range (Windows locks are
#: mandatory for reads too).
_LOCK_OFFSET = 1 << 30

#: A writer that finds the lock taken tries again this many times, this far
#: apart: long enough to outlast a probe (`probe` holds it for microseconds),
#: far short of anything that waits on a real writer.
ACQUIRE_ATTEMPTS = 6
ACQUIRE_WAIT_S = 0.05

#: Times a taken lock may turn out to be on a file already removed (`release`
#: of the holder before) before giving up: each is a fresh file, so more than
#: a couple means something else is deleting it.
_REOPENS = 20

#: The most of a lock file read for its holder: a record is a few hundred bytes.
_MAX_RECORD = 4096

_OPEN = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
_PEEK = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)


@dataclass(frozen=True)
class Holder:
    """Who holds a story's lock, as its record says."""

    pid: int | None = None
    #: The command, e.g. `mnp-story generate` or `mnp-web edit`. Never its
    #: arguments: a premise or a note is not repeated anywhere it is not owed.
    command: str | None = None
    #: When it took the lock, ISO 8601 UTC.
    since: str | None = None

    def as_json(self) -> dict:
        return {"pid": self.pid, "command": self.command, "since": self.since}

    def describe(self) -> str:
        """`mnp-story generate (pid 1234, since 2026-10-10T09:00:00+00:00)`."""
        facts = [f"pid {self.pid}" if self.pid is not None else "", ""]
        if self.since:
            facts[1] = f"since {self.since}"
        shown = [f for f in facts if f]
        who = self.command or "another process"
        return who + (f" ({', '.join(shown)})" if shown else "")


class StoryLocked(MnpError):
    """Another writer holds this story's lock. Nothing was written."""

    exit_code = 2

    def __init__(
        self, root: Path, holder: Holder | None, *, this_process: bool = False
    ) -> None:
        self.root = Path(root)
        self.holder = holder
        self.this_process = this_process
        if holder is None:
            who = "another process (it left no record of who it is)"
        elif this_process:
            who = f"this process, for another task: {holder.describe()}"
        else:
            who = holder.describe()
        super().__init__(
            f"{self.root} is being written by {who}. One writer at a time per story "
            "folder: wait for it to finish, or stop it, and try again. Nothing was "
            "written or spent."
        )

    def as_json(self) -> dict:
        return {
            "path": str(self.root / LOCK_FILE),
            "held": True,
            **(self.holder or Holder()).as_json(),
            "this_process": self.this_process,
        }


def lock_root(folder: Path) -> Path:
    """The folder whose `.work/` holds the lock governing `folder`.

    The folder itself, or — for one part of a story in parts, by its
    manifest (`part.of > 1`), never its name — the story's root, where the
    checkpoint lives (the rule `mnp_story.checkpoint_view.story_root` uses).
    A manifest that does not read is the folder's own.
    """
    folder = Path(folder)
    if (folder / "bundle.json").is_file():
        from mnp_core.models.bundle import read_manifest

        try:
            manifest = read_manifest(folder, program="mnp-story")
        except MnpError:
            return folder
        if manifest.part.of > 1:
            return folder.resolve().parent
    return folder


def lock_path(folder: Path) -> Path:
    """Where the lock governing `folder` lives."""
    return lock_root(folder) / LOCK_FILE


# -- the OS lock ---------------------------------------------------------------


def _try_lock(fd: int) -> bool:
    """Take the lock on `fd` without waiting. False when someone holds it."""
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(fd: int) -> None:
    with contextlib.suppress(OSError):
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)


def _still_there(fd: int, path: Path) -> bool:
    """Whether `fd` is still the file at `path`: not removed by the holder
    that let it go a moment ago (whoever locks a removed file holds nothing)."""
    try:
        here = os.stat(path, follow_symlinks=False)
        mine = os.fstat(fd)
    except OSError:
        return False
    return (here.st_ino, here.st_dev) == (mine.st_ino, mine.st_dev)


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def _unsafe(root: Path, path: Path) -> str:
    """Why `path` (the lock file) may not be opened, or ''."""
    work = path.parent
    if (work.exists() or work.is_symlink()) and (
        work.is_symlink() or not work.is_dir() or not _inside(root, work)
    ):
        return f"{work} is not a folder inside {root} (a link out of it, or a file)"
    if path.is_symlink():
        return f"{path} is a link"
    if path.exists():
        if not path.is_file():
            return f"{path} is not a file"
        if not _inside(root, path):
            return f"{path} resolves outside {root}"
    return ""


def _open(path: Path) -> int:
    """The lock file, created if need be, refused unless a plain file of one link."""
    try:
        fd = os.open(path, _OPEN, 0o644)
    except OSError as exc:
        raise ConfigError(
            f"{path} could not be opened as this story's lock: {exc.strerror or exc}"
        ) from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise ConfigError(
                f"{path} is not a plain file (a second hard link, or not a file), "
                "so it is not used as this story's lock. Remove it and try again."
            )
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read_record(fd: int) -> Holder | None:
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        raw = os.read(fd, _MAX_RECORD)
    except OSError:
        return None
    return _parse(raw)


def _parse(raw: bytes) -> Holder | None:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    command = data.get("command")
    since = data.get("since")
    return Holder(
        pid=pid if isinstance(pid, int) and not isinstance(pid, bool) else None,
        command=command[:80] if isinstance(command, str) and command else None,
        since=since[:40] if isinstance(since, str) and since else None,
    )


def _write_record(fd: int, holder: Holder) -> None:
    data = json.dumps({"lock_version": 1, **holder.as_json()}).encode("utf-8")
    with contextlib.suppress(OSError):
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, data)


def _missing_from(root: Path) -> list[Path]:
    """`root/.work`, `root` and the ancestors `mkdir(parents=True)` would
    create for it, deepest first: those that do not exist yet."""
    missing = []
    for folder in (root / ".work", root, *root.parents):
        if folder.exists() or folder.is_symlink():
            break
        missing.append(folder)
    return missing


# -- this process's holdings -----------------------------------------------------


@dataclass
class _Held:
    fd: int
    thread: int
    count: int
    holder: Holder
    path: Path
    #: Folders taking the lock created, deepest first: removed again on
    #: release once empty.
    created: list[Path]


_REGISTRY: dict[str, _Held] = {}
_REGISTRY_LOCK = threading.Lock()


def _key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _let_go(held: _Held) -> None:
    """Unlock and remove the lock file, then any folder only it needed.

    Elsewhere the file is removed while still locked, so a writer waiting on
    it finds, once it has the lock, that it holds a removed file and opens
    the new one (`_still_there`). Windows refuses to remove a file anyone
    holds open, so there it is closed first and removed only if nobody has
    it open — whoever does keeps it, and locks it.
    """
    fd = held.fd
    with contextlib.suppress(OSError):
        os.ftruncate(fd, 0)
    if os.name != "nt":
        with contextlib.suppress(OSError):
            os.unlink(held.path)
    _unlock(fd)
    with contextlib.suppress(OSError):
        os.close(fd)
    if os.name == "nt":
        with contextlib.suppress(OSError):
            os.unlink(held.path)
    for folder in held.created:
        try:
            folder.rmdir()
        except OSError:
            return


class StoryLock:
    """The lock governing one story folder, taken by `acquire`.

    Released by `release` (or leaving the `with` block); the operating
    system releases it anyway when the process ends.
    """

    def __init__(self, folder: Path, *, command: str) -> None:
        self.root = lock_root(folder)
        self.path = self.root / LOCK_FILE
        self.command = command
        self._key: str | None = None

    @property
    def held(self) -> bool:
        return self._key is not None

    def acquire(self) -> StoryLock:
        """Take it, or raise `StoryLocked` naming the holder.

        Creates the root and its `.work/` when they do not exist yet (a new
        run's folder). Raises `ConfigError` for a lock file that is not safe
        to open (`_unsafe`) or a folder that cannot hold one.
        """
        if self._key is not None:
            return self
        created = _missing_from(self.root)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            problem = _unsafe(self.root, self.path)
            if problem:
                raise ConfigError(f"{problem}, so this story's lock is not taken there")
            self.path.parent.mkdir(exist_ok=True)
        except OSError as exc:
            raise ConfigError(
                f"{self.path.parent} could not be made to hold this story's lock: "
                f"{exc.strerror or exc}"
            ) from exc
        key = _key(self.path)
        me = threading.get_ident()
        with _REGISTRY_LOCK:
            mine = _REGISTRY.get(key)
            if mine is not None:
                if mine.thread != me:
                    raise StoryLocked(self.root, mine.holder, this_process=True)
                mine.count += 1
                self._key = key
                return self
            fd = self._take()
            holder = Holder(
                pid=os.getpid(),
                command=self.command,
                since=datetime.now(UTC).isoformat(timespec="seconds"),
            )
            _write_record(fd, holder)
            _REGISTRY[key] = _Held(
                fd=fd, thread=me, count=1, holder=holder, path=self.path, created=created
            )
            self._key = key
        return self

    def _take(self) -> int:
        """The locked descriptor of the file at `path`, or `StoryLocked`."""
        refused = 0
        for _ in range(ACQUIRE_ATTEMPTS + _REOPENS):
            fd = _open(self.path)
            if _try_lock(fd):
                if _still_there(fd, self.path):
                    return fd
                # The holder before let go and removed it: the next is new.
                _unlock(fd)
                os.close(fd)
                continue
            refused += 1
            if refused >= ACQUIRE_ATTEMPTS:
                holder = _read_record(fd)
                os.close(fd)
                raise StoryLocked(self.root, holder)
            os.close(fd)
            time.sleep(ACQUIRE_WAIT_S)
        raise ConfigError(
            f"{self.path} kept disappearing as it was locked; something other than "
            "mnp-story is removing it"
        )

    def release(self) -> None:
        """Let go: the last release of a re-entered lock unlocks it."""
        key, self._key = self._key, None
        if key is None:
            return
        with _REGISTRY_LOCK:
            mine = _REGISTRY.get(key)
            if mine is None:
                return
            mine.count -= 1
            if mine.count > 0:
                return
            del _REGISTRY[key]
            _let_go(mine)

    def __enter__(self) -> StoryLock:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()


@contextlib.contextmanager
def hold_story(folder: Path, *, command: str) -> Iterator[StoryLock]:
    """`with hold_story(folder, command=...)`: the story's lock for the block."""
    lock = StoryLock(folder, command=command).acquire()
    try:
        yield lock
    finally:
        lock.release()


def probe(folder: Path) -> dict:
    """Whether the story governing `folder` is being written, and by whom.

    Read-only: with no lock file nothing is held and nothing is created; with
    one, it is opened for reading and the lock tried for an instant. Always
    the same keys: `path`, `held`, `pid`, `command`, `since`, `this_process`.
    """
    root = lock_root(folder)
    path = root / LOCK_FILE
    out: dict = {
        "path": str(path),
        "held": False,
        **Holder().as_json(),
        "this_process": False,
    }
    if not path.is_file():
        return out
    with _REGISTRY_LOCK:
        mine = _REGISTRY.get(_key(path))
        if mine is not None:
            out.update(held=True, this_process=True, **mine.holder.as_json())
            return out
    if _unsafe(root, path):
        return out
    try:
        fd = os.open(path, _PEEK)
    except OSError:
        return out
    try:
        if _try_lock(fd):
            _unlock(fd)
            return out
        holder = _read_record(fd)
    finally:
        os.close(fd)
    out["held"] = True
    if holder is not None:
        out.update(holder.as_json())
    return out


__all__ = [
    "ACQUIRE_ATTEMPTS",
    "ACQUIRE_WAIT_S",
    "LOCK_FILE",
    "Holder",
    "StoryLock",
    "StoryLocked",
    "hold_story",
    "lock_path",
    "lock_root",
    "probe",
]
