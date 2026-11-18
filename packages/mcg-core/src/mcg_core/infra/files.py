"""Writing and replacing a file that another process may be reading.

Every bundle file is written to a temporary file beside it and moved over the
old one, so a reader never sees half a file. On Windows that move fails while
anyone has the target open: Python opens files without `FILE_SHARE_DELETE`, so
`MoveFileEx` onto an open file raises `PermissionError` (WinError 5) for as
long as the reader holds it.

That reader exists: `mcg-web` reads bundles while `mcg-content` writes them
(PRD 12.3), and a Library view that lands on the moment `generate` replaces
`bundle.json` would otherwise kill the writer — after the paid run, before
its verdict is on disk. A reader holds its handle for milliseconds, so a few
short retries outlast it.

**The temporary file is created, never opened** (`write_text`). A predictable
name — `script.json.part` — is one a bundle can already hold: a tar or a git
checkout keeps links, and a `script.json.part` linking to a file outside the
stories root was written through by the first save, the rename then leaving
`script.json` itself a link to that file. A hard link does the same with no
privilege on Windows, and no containment check can see one. So the name is
random and the file is created with `O_CREAT | O_EXCL`, which follows no link
of either kind: whatever sat at a guessable name is never touched.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import time
from pathlib import Path

#: Attempts, and the wait before the second; each wait is one step longer.
#: About 1.4 s in all — far past any read, short of anything a person notices.
REPLACE_ATTEMPTS = 8
REPLACE_WAIT_S = 0.05

#: `O_EXCL` refuses a name that exists, a link included; `O_BINARY` keeps the
#: C runtime on Windows from translating newlines a second time under the text
#: layer's own translation; `O_NOFOLLOW` where the platform has it.
_CREATE = (
    os.O_WRONLY
    | os.O_CREAT
    | os.O_EXCL
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
)


def replace(
    source: Path,
    target: Path,
    *,
    attempts: int = REPLACE_ATTEMPTS,
    wait_s: float = REPLACE_WAIT_S,
) -> None:
    """`source.replace(target)`, retried while `target` is held open elsewhere.

    Only `PermissionError` is retried, and the last one is raised: a target
    that stays locked, or a directory that is genuinely read-only, is a real
    failure and says so.
    """
    for attempt in range(1, attempts + 1):
        try:
            Path(source).replace(target)
            return
        except PermissionError:
            if attempt >= attempts:
                raise
            time.sleep(wait_s * attempt)


def _create_temp(target: Path) -> tuple[int, Path]:
    """A new, empty file beside `target` under a name nobody could have
    planted, and its descriptor. Mode 0o666 before the umask, as `open`
    creates a file — a bundle file stays as readable as it always was.
    The target's folder is created if it does not exist yet."""
    target.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(64):
        tmp = target.with_name(f"{target.name}.{secrets.token_hex(6)}.part")
        try:
            return os.open(tmp, _CREATE, 0o666), tmp
        except FileExistsError:
            continue
    raise FileExistsError(f"could not create a temporary file beside {target}")


def write_text(target: Path, text: str, *, encoding: str = "utf-8") -> None:
    """`text` into `target`, whole or not at all.

    Written to a freshly created temporary file beside it (see the module
    docstring) and moved over it with `replace`. Text mode exactly as
    `Path.write_text` opens it — newlines translated the platform's way — so
    the bytes are the ones every bundle writer has always written. The
    temporary file is removed if anything fails.
    """
    target = Path(target)
    fd, tmp = _create_temp(target)
    try:
        with open(fd, "w", encoding=encoding) as out:
            out.write(text)
        replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_bytes(target: Path, data: bytes) -> None:
    """`data` into `target`, whole or not at all, as `write_text` writes."""
    target = Path(target)
    fd, tmp = _create_temp(target)
    try:
        with open(fd, "wb") as out:
            out.write(data)
        replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


__all__ = ["REPLACE_ATTEMPTS", "REPLACE_WAIT_S", "replace", "write_bytes", "write_text"]
